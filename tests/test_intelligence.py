"""Tests for features, alerts, drift and the ML layer. Run: python -m unittest discover tests"""

from datetime import datetime, timedelta
from pathlib import Path
import sys
import unittest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "twin"))
from alerts import AlertEngine, AlertLearner, part_of_day, percentile  # noqa: E402
from drift import DriftMonitor, baseline_from, mix_distance  # noqa: E402
from features import ACTIVITY_CLASS, CLASSES, FeatureTracker  # noqa: E402
from model import HomeModel, load_home  # noqa: E402

HOME = load_home(ROOT / "config" / "home.json")
T0 = datetime(2011, 5, 1, 14, 0, 0)


def reading(sensor, value, seconds, start=T0):
    kind = {"M": "motion", "D": "door", "T": "temperature"}[sensor[0]]
    return {"sensor_id": sensor, "sensor_type": kind, "value": value, "raw_value": str(value),
            "timestamp": (start + timedelta(seconds=seconds)).isoformat()}


LIMITS = {
    "inactivity_seconds": {"living|afternoon": 3600.0}, "inactivity_default_seconds": 7200.0,
    "door_open_seconds": {"D001": 600.0}, "away_seconds": 4 * 3600.0,
    "temperature_range": {"kitchen": [15.0, 35.0]},
    "sensor_silent_seconds": {"M019": 24 * 3600.0},
    "night_hours": [2, 3, 4], "night_motion_outside_bedroom": 3,
}


class Features(unittest.TestCase):
    def test_vector_matches_the_feature_names(self):
        tracker = FeatureTracker(HOME)
        vector = tracker.update("M019", "ON", T0, "kitchen", T0)
        self.assertEqual(len(vector), len(tracker.names))
        self.assertEqual(vector[tracker.names.index("count5m_M019")], 1)
        self.assertEqual(vector[tracker.names.index("last_sensor_M019")], 1)
        self.assertEqual(vector[tracker.names.index("resident_in_kitchen")], 1)

    def test_only_motion_on_produces_a_vector(self):
        tracker = FeatureTracker(HOME)
        self.assertIsNone(tracker.update("M019", "OFF", T0))
        self.assertIsNone(tracker.update("D001", "OPEN", T0))
        self.assertIsNone(tracker.update("T003", 21.5, T0))

    def test_counts_forget_readings_older_than_five_minutes(self):
        tracker = FeatureTracker(HOME)
        tracker.update("M019", "ON", T0)
        tracker.update("M019", "ON", T0 + timedelta(minutes=1))
        vector = tracker.update("M015", "ON", T0 + timedelta(minutes=5, seconds=30))
        self.assertEqual(vector[tracker.names.index("count5m_M019")], 1)
        self.assertEqual(vector[tracker.names.index("motion_events5m")], 2)

    def test_door_use_is_remembered(self):
        tracker = FeatureTracker(HOME)
        tracker.update("D004", "OPEN", T0)
        vector = tracker.update("M030", "ON", T0 + timedelta(seconds=5))
        self.assertEqual(vector[tracker.names.index("door_events5m_D004")], 1)
        self.assertEqual(vector[tracker.names.index("door_open_D004")], 1)

    def test_every_class_has_a_source_activity(self):
        self.assertEqual(set(ACTIVITY_CLASS.values()), set(CLASSES))


class Alerts(unittest.TestCase):
    def setUp(self):
        self.model = HomeModel(HOME)
        self.engine = AlertEngine(HOME, LIMITS)

    def kinds(self, seconds, start=T0):
        now = start + timedelta(seconds=seconds)
        self.model.tick(now)
        raised, cleared = self.engine.evaluate(self.model, now)
        return [a["type"] for a in raised], [a["type"] for a in cleared]

    def test_inactivity_raises_after_the_limit_and_clears_on_motion(self):
        self.model.apply(reading("M009", "ON", 0))
        self.assertEqual(self.kinds(3000), ([], []))
        self.assertEqual(self.kinds(3700), (["unusual_inactivity"], []))
        self.assertEqual(self.kinds(3800), ([], []))              # still active, not raised twice
        self.model.apply(reading("M009", "ON", 3900))
        self.assertEqual(self.kinds(3901), ([], ["unusual_inactivity"]))

    def test_exit_door_open_too_long(self):
        self.model.apply(reading("M011", "ON", 0))
        self.model.apply(reading("D001", "OPEN", 10))
        self.model.apply(reading("M020", "ON", 20))
        self.assertEqual(self.kinds(500)[0], [])
        self.assertEqual(self.kinds(700)[0], ["door_open_too_long"])
        self.model.apply(reading("D001", "CLOSE", 710))
        self.assertEqual(self.kinds(711), ([], ["door_open_too_long"]))

    def test_away_unusually_long(self):
        self.model.apply(reading("M030", "ON", 0))
        self.model.apply(reading("D004", "OPEN", 5))
        self.model.apply(reading("D004", "CLOSE", 10))
        self.assertEqual(self.kinds(3600)[0], [])
        self.assertEqual(self.model.resident["presence"], "away")
        self.assertEqual(self.kinds(5 * 3600)[0], ["away_unusually_long"])

    def test_room_too_hot_and_too_cold(self):
        self.model.apply(reading("T003", 36.0, 0))
        self.assertEqual(self.kinds(1)[0], ["room_too_hot"])
        self.model.apply(reading("T003", 22.0, 600))
        self.assertEqual(self.kinds(601), ([], ["room_too_hot"]))
        self.model.apply(reading("T003", 12.0, 1200))
        self.assertEqual(self.kinds(1201)[0], ["room_too_cold"])

    def test_sensor_silent(self):
        self.model.apply(reading("M019", "ON", 0))
        self.assertNotIn("sensor_silent", self.kinds(23 * 3600)[0])
        self.model.apply(reading("M009", "ON", 23 * 3600))        # the resident is fine, M019 is not
        self.assertIn("sensor_silent", self.kinds(25 * 3600)[0])

    def test_night_wandering_counts_only_motion_outside_the_bedroom_at_night(self):
        night = datetime(2011, 5, 2, 3, 0, 0)
        for index, sensor in enumerate(("M003", "M006", "M008", "M020", "M014", "M019", "M015")):
            event = reading(sensor, "ON", index * 20, start=night)
            self.model.apply(event)
            self.engine.observe(self.model, event)
        self.assertEqual(self.kinds(200, start=night)[0], ["night_wandering"])
        # Outside the learned night hours the alert is not active.
        self.assertEqual(self.kinds(3 * 3600, start=night)[1], ["night_wandering"])


class InvalidConditions(unittest.TestCase):
    def setUp(self):
        self.model = HomeModel(HOME)
        self.engine = AlertEngine(HOME, {**LIMITS, "stuck_on_seconds": {"M019": 600.0}})

    def feed(self, event):
        transitions = self.model.apply(event)
        self.engine.observe(self.model, event)
        return transitions

    def kinds(self, seconds):
        now = T0 + timedelta(seconds=seconds)
        self.model.tick(now)
        return [a["type"] for a in self.engine.evaluate(self.model, now)[0]]

    def test_many_sensors_on_at_once_is_a_fault_and_does_not_move_the_resident(self):
        self.feed(reading("M009", "ON", 0))
        self.feed(reading("M009", "OFF", 2))
        motion = [s for s, i in HOME["sensors"].items() if i["sensor_type"] == "motion" and s != "M009"]
        transitions = []
        for index, sensor in enumerate(motion[:14]):
            transitions += self.feed(reading(sensor, "ON", 10 + index * 0.1))
        self.assertIn("sensor_fault_started", [t["type"] for t in transitions])
        self.assertEqual(self.model.resident["room"], "living")   # rolled back to before the burst
        self.assertIn("sensor_fault", self.kinds(20))
        self.assertTrue(self.model.snapshot()["sensor_fault"]["active"])
        self.assertGreater(self.model.counters["motion_ignored_during_fault"], 0)
        # Behaviour alerts are suppressed while the sensors are faulty.
        self.assertNotIn("unusual_inactivity", self.kinds(4000))
        for index, sensor in enumerate(motion[:14]):
            self.feed(reading(sensor, "OFF", 4100 + index))
        self.model.tick(T0 + timedelta(seconds=4200 + 601))
        self.assertFalse(self.model.fault["active"])

    def test_unreadable_value_is_reported_for_an_hour(self):
        self.feed(reading("T003", None, 0))
        self.assertEqual(self.kinds(1), ["sensor_invalid_reading"])
        self.assertIn("sensor_invalid_reading", [a["type"] for a in self.engine.current()])
        self.kinds(3500)
        self.assertIn("sensor_invalid_reading", [a["type"] for a in self.engine.current()])
        self.kinds(3700)
        self.assertNotIn("sensor_invalid_reading", [a["type"] for a in self.engine.current()])

    def test_motion_sensor_stuck_on(self):
        self.feed(reading("M019", "ON", 0))
        self.assertNotIn("sensor_stuck_on", self.kinds(500))
        self.assertIn("sensor_stuck_on", self.kinds(700))


class Adaptation(unittest.TestCase):
    def test_limits_follow_recent_days_and_skip_abnormal_observations(self):
        from alerts import merge_limits
        model, learner = HomeModel(HOME), AlertLearner(HOME)
        day = datetime(2011, 3, 1, 9, 0, 0)

        def door(offset_days, seconds, limits=None):
            start = day + timedelta(days=offset_days)
            for event in (reading("D002", "OPEN", 0, start), reading("D002", "CLOSE", seconds, start)):
                model.apply(event)
                learner.observe(model, event, limits)

        for d in range(10):
            door(d, 60)                                   # an old habit: one minute
        for d in range(40, 50):
            door(d, 300)                                  # a newer habit: five minutes
        old = learner.thresholds("2011-03-01", "2011-03-11")["door_open_seconds"]["D002"]
        new = learner.thresholds("2011-04-01", "2011-04-21")["door_open_seconds"]["D002"]
        self.assertEqual(old, 600.0)                       # floor of 10 minutes
        self.assertEqual(new, 900.0)                       # 3 x 5 minutes: the limit followed the habit
        limits = merge_limits(LIMITS, {"door_open_seconds": {"D002": new}})
        door(51, 7200, limits)                            # a two-hour opening breaks the limit ...
        again = learner.thresholds("2011-04-01", "2011-04-23")["door_open_seconds"]["D002"]
        self.assertEqual(again, new)                       # ... and is not learned as normal
        self.assertEqual(learner.excluded["door_open"], 1)

    def test_merge_keeps_what_could_not_be_learned(self):
        from alerts import merge_limits
        merged = merge_limits(LIMITS, {"away_seconds": None, "door_open_seconds": {"D004": 1200.0}})
        self.assertEqual(merged["away_seconds"], LIMITS["away_seconds"])
        self.assertEqual(merged["door_open_seconds"], {"D001": 600.0, "D004": 1200.0})


class Learning(unittest.TestCase):
    def test_limits_come_from_what_was_observed(self):
        model, learner = HomeModel(HOME), AlertLearner(HOME)
        events = [reading("M009", "ON", 0), reading("M009", "ON", 1200), reading("T003", 20.0, 1300),
                  reading("T003", 24.0, 1400), reading("D001", "OPEN", 1500), reading("D001", "CLOSE", 1560),
                  reading("M009", "ON", 1600)]
        for event in events:
            model.apply(event)
            learner.observe(model, event)
        limits = learner.thresholds()
        self.assertEqual(limits["inactivity_seconds"]["living|afternoon"], 1800.0)   # 1.5 x 20 minutes
        self.assertEqual(limits["door_open_seconds"]["D001"], 600.0)                 # floor of 10 minutes
        low, high = limits["temperature_range"]["kitchen"]
        self.assertLess(low, 20.0 - 1.9)
        self.assertGreater(high, 24.0 + 1.9)

    def test_helpers(self):
        self.assertEqual(percentile([1, 2, 3, 4, 5], 50), 3)
        self.assertEqual([part_of_day(h) for h in (3, 8, 14, 20, 23)],
                         ["night", "morning", "afternoon", "evening", "night"])


class Drift(unittest.TestCase):
    def predictions(self, days, confidence, labels=("Leisure", "Kitchen", "Sleep", "Leisure")):
        start = datetime(2011, 4, 1, 8, 0, 0)
        return [(start + timedelta(days=day, minutes=i), labels[i % len(labels)], confidence)
                for day in range(days) for i in range(40)]

    def test_mix_distance(self):
        self.assertEqual(mix_distance({"a": 1.0}, {"a": 1.0}), 0.0)
        self.assertEqual(mix_distance({"a": 1.0}, {"b": 1.0}), 1.0)

    def test_same_behaviour_is_not_flagged(self):
        baseline = baseline_from(self.predictions(20, 0.85), 0.55)
        monitor = DriftMonitor(baseline, 0.55)
        for item in self.predictions(8, 0.84):
            monitor.add(*item)
        self.assertFalse(monitor.status()["model_may_be_outdated"])

    def test_falling_confidence_is_flagged(self):
        baseline = baseline_from(self.predictions(20, 0.85), 0.55)
        monitor = DriftMonitor(baseline, 0.55)
        for item in self.predictions(8, 0.50):
            monitor.add(*item)
        status = monitor.status()
        self.assertTrue(status["model_may_be_outdated"])
        self.assertEqual(status["low_confidence_share"], 1.0)

    def test_changed_activity_mix_is_flagged(self):
        baseline = baseline_from(self.predictions(20, 0.85), 0.55)
        monitor = DriftMonitor(baseline, 0.55)
        for item in self.predictions(8, 0.85, labels=("Work",)):
            monitor.add(*item)
        self.assertTrue(monitor.status()["model_may_be_outdated"])

    def test_no_verdict_before_three_days(self):
        baseline = baseline_from(self.predictions(20, 0.85), 0.55)
        monitor = DriftMonitor(baseline, 0.55)
        for item in self.predictions(2, 0.30):
            monitor.add(*item)
        self.assertFalse(monitor.status()["model_may_be_outdated"])


class Layer(unittest.TestCase):
    """The ML layer with a stand-in classifier, so the test needs no trained model."""

    def make(self):
        from intelligence import Intelligence
        layer = Intelligence.__new__(Intelligence)
        layer.home, layer.classes, layer.threshold, layer.model_name = HOME, CLASSES, 0.55, "stub"
        layer.limits = LIMITS
        layer.baseline = None
        layer.base_learner, layer.adaptive = None, False
        layer.reset()

        class Stub:
            def predict_proba(self, rows):
                kitchen = rows[0][layer.tracker.names.index("resident_in_kitchen")]
                return [[0.02, 0.0, 0.9, 0.03, 0.05, 0.0] if kitchen else [0.1, 0.0, 0.2, 0.2, 0.4, 0.1]]
        layer.classifier = Stub()
        return layer

    def test_activity_is_set_changes_once_and_marks_guesses(self):
        layer, model = self.make(), HomeModel(HOME)
        event = reading("M019", "ON", 0)
        model.apply(event)
        transitions = layer.on_event(model, event)
        self.assertEqual([t["type"] for t in transitions], ["activity_changed"])
        self.assertEqual((model.activity["label"], model.activity["is_guess"]), ("Kitchen", False))
        event = reading("M015", "ON", 5)
        model.apply(event)
        self.assertEqual(layer.on_event(model, event), [])          # same activity: no new transition
        event = reading("M014", "ON", 30)
        model.apply(event)
        layer.on_event(model, event)
        self.assertEqual((model.activity["label"], model.activity["is_guess"]), ("Leisure", True))

    def test_no_activity_while_away_and_alerts_reach_the_snapshot(self):
        layer, model = self.make(), HomeModel(HOME)
        for event in (reading("M030", "ON", 0), reading("D004", "OPEN", 5), reading("D004", "CLOSE", 9)):
            model.apply(event)
            layer.on_event(model, event)
        model.tick(T0 + timedelta(hours=5))
        transitions = layer.on_tick(model, model.now)
        self.assertIsNone(model.activity)
        self.assertIn("away_unusually_long", [t.get("alert") for t in transitions])
        self.assertEqual(model.snapshot()["alerts"][0]["type"], "away_unusually_long")


class DayTotals(unittest.TestCase):
    def test_sums_time_per_label_and_keeps_only_24_hours(self):
        from daysummary import DaySummary
        day = DaySummary()
        day.update(T0, None)                                   # nothing known yet: not counted
        day.update(T0 + timedelta(hours=1), "Sleep")
        day.update(T0 + timedelta(hours=9), "Kitchen")
        day.update(T0 + timedelta(hours=10), "Away")
        summary = day.summary(T0 + timedelta(hours=12))
        self.assertEqual(summary["hours"], {"Sleep": 8.0, "Away": 2.0, "Kitchen": 1.0})
        self.assertEqual(summary["covered_hours"], 12.0)
        later = day.summary(T0 + timedelta(hours=30))           # window now starts at hour 6
        self.assertEqual(later["covered_hours"], 24.0)
        self.assertEqual(later["hours"], {"Away": 20.0, "Sleep": 3.0, "Kitchen": 1.0})


if __name__ == "__main__":
    unittest.main()
