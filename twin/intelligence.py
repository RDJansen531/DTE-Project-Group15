"""The machine-learning layer of the twin: activity recognition, alerts and drift.

It adds knowledge to the home model after every reading and every clock tick:
``model.activity``, ``model.alerts``, ``model.drift``, ``model.activity_24h`` and
``model.alert_limits``. The same class runs in the live twin and in the offline
evaluation.

With ``adaptive=True`` (the default) the alert limits are re-learned at the start
of every dataset day from the previous ``ADAPT_WINDOW_DAYS`` days, so they follow
gradual changes in the resident's routine (drift). Observations that broke the
limits in force are not learned from.
"""

import copy
from collections import deque
from datetime import datetime, timedelta
import json
from pathlib import Path

from alerts import AlertEngine, merge_limits

ADAPT_WINDOW_DAYS = 60
from daysummary import DaySummary
from drift import DriftMonitor
from features import FeatureTracker, smooth


class Intelligence:
    def __init__(self, home, models_dir, adaptive=True):
        import joblib   # imported here so the twin can still start without scikit-learn
        models_dir = Path(models_dir)
        bundle = joblib.load(models_dir / "activity_model.joblib")
        self.classifier, self.classes = bundle["model"], list(bundle["classes"])
        self.threshold, self.model_name = bundle["confidence_threshold"], bundle["name"]
        self.tau = bundle.get("smoothing_seconds", 0)
        if hasattr(self.classifier, "n_jobs"):
            self.classifier.n_jobs = 1      # one reading at a time: threads only add overhead
        self.limits = json.loads((models_dir / "alert_thresholds.json").read_text(encoding="utf-8"))
        self.baseline = json.loads((models_dir / "drift_baseline.json").read_text(encoding="utf-8"))
        self.base_learner = None
        learner_file = models_dir / "alert_learner.joblib"
        if adaptive and learner_file.exists():
            self.base_learner = joblib.load(learner_file)
        self.adaptive = self.base_learner is not None
        self.home = home
        self.reset()

    def reset(self):
        self.tracker = FeatureTracker(self.home)
        self.engine = AlertEngine(self.home, self.limits)
        self.drift = DriftMonitor(self.baseline, self.threshold)
        self.smoothed, self.smoothed_at = None, None
        self.day = DaySummary()
        # A restart must not keep what was learned during the previous run.
        self.learner = copy.deepcopy(self.base_learner) if self.adaptive else None
        self.limits_day = None
        self.recent_activity = deque()   # (time, activity) for rolling back after a sensor fault
        self.fault_handled = False
        self.limits_info = {"mode": "static", "learned_from": self.limits.get("learned_from"),
                            "updated": None, "night_hours": self.limits.get("night_hours")}

    def features(self, model, event):
        """Update alerts, adaptive limits and the feature history.

        Returns a feature vector at a motion ON, else None. Motion during a sensor
        fault is not used: it does not describe what the resident is doing.
        """
        if event["sensor_id"] not in self.home["sensors"]:
            return None
        self.engine.observe(model, event)
        if self.learner:
            self.learner.observe(model, event, self.engine.limits)
        if event["value"] is None:
            return None
        if model.fault["active"] and event["sensor_type"] == "motion":
            if not self.fault_handled:
                # The predictions just before detection came from the fault: go back to the one before.
                since = model.fault["since"] - timedelta(seconds=5)
                before = [activity for moment, activity in self.recent_activity if moment < since]
                if before:
                    model.activity = before[-1]
                self.fault_handled = True
            return None
        self.fault_handled = False
        if event["sensor_type"] == "motion":
            stamp = datetime.fromisoformat(event["timestamp"])
            self.recent_activity.append((stamp, model.activity))
            while len(self.recent_activity) > 1 and (stamp - self.recent_activity[1][0]).total_seconds() > 30:
                self.recent_activity.popleft()
        return self.tracker.update(event["sensor_id"], event["value"],
                                   datetime.fromisoformat(event["timestamp"]),
                                   model.resident["room"], model.resident["since"])

    def warm(self, model, event):
        """Used while building the initial situation: remember history, predict nothing."""
        self.features(model, event)

    def on_event(self, model, event, probabilities=None):
        """Call after ``model.apply(event)``. Returns extra transitions."""
        transitions = []
        vector = self.features(model, event)
        if vector is not None:
            if probabilities is None:
                probabilities = self.classifier.predict_proba([vector])[0]
            transitions += self.set_activity(model, datetime.fromisoformat(event["timestamp"]), probabilities)
        return transitions + self.on_tick(model, model.now)

    def set_activity(self, model, stamp, probabilities):
        pause = (stamp - self.smoothed_at).total_seconds() if self.smoothed_at else 0.0
        probabilities = self.smoothed = smooth(self.smoothed, probabilities, pause, getattr(self, "tau", 0))
        self.smoothed_at = stamp
        best = max(range(len(self.classes)), key=lambda index: probabilities[index])
        label, confidence = self.classes[best], float(probabilities[best])
        self.drift.add(stamp, label, confidence)
        previous = model.activity
        changed = not previous or previous["label"] != label
        model.activity = {
            "label": label,
            "confidence": round(confidence, 3),
            "is_guess": confidence < self.threshold,
            "since": stamp.isoformat() if changed else previous["since"],
            "probabilities": {name: round(float(p), 3) for name, p in zip(self.classes, probabilities)},
        }
        if not changed:
            return []
        return [{"type": "activity_changed", "timestamp": stamp.isoformat(), "activity": label,
                 "previous_activity": previous["label"] if previous else None,
                 "confidence": round(confidence, 3), "is_guess": confidence < self.threshold}]

    def relearn(self, now):
        """At the start of a new dataset day, re-learn the alert limits from recent days."""
        day = now.date()
        if not self.learner or day == self.limits_day:
            return
        start = day - timedelta(days=ADAPT_WINDOW_DAYS)
        learned = self.learner.thresholds(start.isoformat(), day.isoformat(),
                                          source=f"last {ADAPT_WINDOW_DAYS} days before {day.isoformat()}")
        self.engine.limits = merge_limits(self.limits, learned)
        self.limits_day = day
        self.limits_info = {"mode": "adaptive", "learned_from": learned["learned_from"],
                            "updated": day.isoformat(), "days": learned["days"],
                            "night_hours": self.engine.limits.get("night_hours"),
                            "excluded_as_abnormal": dict(self.learner.excluded)}

    def on_tick(self, model, now):
        """Call after ``model.tick(now)``. Returns alert transitions."""
        if self.learner:
            self.learner.tick(model, now, self.engine.limits)
            self.relearn(now)
        model.alert_limits = self.limits_info
        if model.resident["presence"] == "away":
            model.activity = None
            self.smoothed, self.smoothed_at = None, None
        raised, cleared = self.engine.evaluate(model, now)
        model.alerts = self.engine.current()
        model.drift = self.drift.status()
        if model.resident["presence"] == "away":
            label = "Away"
        else:
            # Before the first motion of a replay there is no prediction yet.
            label = str(model.activity["label"]) if model.activity else "Unknown"
        self.day.update(now, label)
        model.activity_24h = self.day.summary(now)
        stamp = now.isoformat()
        return ([{"type": "alert_raised", "timestamp": stamp, "alert": a["type"], "message": a["message"]}
                 for a in raised]
                + [{"type": "alert_cleared", "timestamp": stamp, "alert": a["type"], "id": a["id"]}
                   for a in cleared])
