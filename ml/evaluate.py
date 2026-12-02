"""Evaluate the complete twin (home model + activity model + alerts + drift) on one split.

Run: python ml/evaluate.py --split replay
No broker is needed. The annotations are used only to score the predictions.
"""

import argparse
from collections import Counter, defaultdict
from datetime import datetime, timedelta
import json
from pathlib import Path
import sys

import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parent))
from common import Labels, TICK, default_paths, read_events, run_split, start_model  # noqa: E402
from features import CLASSES  # noqa: E402
from intelligence import Intelligence  # noqa: E402

HOLD_CAP = 6 * 3600.0     # a prediction is not counted as "held" for longer than this


def scores(confusion, labels):
    """Per-class precision, recall and F1 plus accuracy and macro-F1 from a weighted confusion matrix."""
    result, f1s = {}, []
    total = sum(confusion.values())
    correct = sum(confusion[label, label] for label in labels)
    for label in labels:
        true = sum(confusion[label, other] for other in labels)
        predicted = sum(confusion[other, label] for other in labels)
        hit = confusion[label, label]
        precision = hit / predicted if predicted else 0.0
        recall = hit / true if true else 0.0
        f1 = 2 * precision * recall / (precision + recall) if precision + recall else 0.0
        result[label] = {"support": true, "precision": precision, "recall": recall, "f1": f1}
        if true:
            f1s.append(f1)
    return {"accuracy": correct / total if total else 0.0,
            "macro_f1": sum(f1s) / len(f1s) if f1s else 0.0,
            "classes_present": len(f1s), "per_class": result}


def batch_predictions(data, split, home, models):
    """Pass 1: collect the feature vectors and predict them in one batch (fast)."""
    intelligence = Intelligence(home, models, adaptive=False)
    stamps, rows = zip(*run_split(data, split, home))
    return stamps, intelligence.classifier.predict_proba(np.asarray(rows, dtype=np.float32))


def evaluate(data, split, home, models, adaptive=True, batch=None):
    intelligence = Intelligence(home, models, adaptive=adaptive)
    labels = Labels(Path(data) / split / "annotations.jsonl")
    stamps, probabilities = batch or batch_predictions(data, split, home, models)
    predicted, confidence = [], []     # filled in pass 2, after the twin's own smoothing
    limit_log = []                     # the alert limits in force on each day

    # Pass 2: run the twin exactly as it runs live, feeding it those predictions.
    directory = Path(data) / split
    model = start_model(home, directory)
    intelligence.reset()
    alerts, changes, index = [], 0, 0
    active_seconds = defaultdict(float)
    previous = model.now

    def account(transitions, seconds):
        nonlocal changes
        for alert in intelligence.engine.current():
            active_seconds[alert["type"]] += seconds
        for transition in transitions:
            if transition["type"] == "alert_raised":
                alerts.append(transition)
            changes += transition["type"] == "activity_changed"

    def log_limits():
        if intelligence.limits_day and (not limit_log or limit_log[-1]["date"] != intelligence.limits_day.isoformat()):
            limits = intelligence.engine.limits
            limit_log.append({"date": intelligence.limits_day.isoformat(), "night_hours": limits["night_hours"],
                              "night_motion_outside_bedroom": limits["night_motion_outside_bedroom"],
                              "door_open_seconds": limits["door_open_seconds"],
                              "away_seconds": limits["away_seconds"]})

    for event in read_events(directory):
        stamp = datetime.fromisoformat(event["timestamp"])
        while previous + TICK < stamp:
            previous += TICK
            model.tick(previous)
            account(intelligence.on_tick(model, previous), TICK.total_seconds())
            log_limits()
        seconds, previous = (stamp - previous).total_seconds(), stamp
        model.apply(event)
        vector = intelligence.features(model, event)
        transitions = []
        if vector is not None:
            transitions += intelligence.set_activity(model, stamp, probabilities[index])
            predicted.append(model.activity["label"])
            confidence.append(model.activity["confidence"])
            index += 1
        account(transitions + intelligence.on_tick(model, model.now), max(0.0, seconds))
    assert index == len(stamps), "live and batch paths disagree on the number of predictions"

    # Score against the annotations: per reading, and weighted by how long each prediction stood.
    by_event, by_time = Counter(), Counter()
    sure_total = sure_correct = guess_total = guess_correct = 0
    for i, stamp in enumerate(stamps):
        truth, episode_end = labels.span(stamp)
        if truth is None:
            continue
        following = stamps[i + 1] if i + 1 < len(stamps) else stamp
        held = min((min(following, episode_end) - stamp).total_seconds(), HOLD_CAP)
        by_event[truth, predicted[i]] += 1
        by_time[truth, predicted[i]] += max(0.0, held)
        if confidence[i] >= intelligence.threshold:
            sure_total += 1
            sure_correct += predicted[i] == truth
        else:
            guess_total += 1
            guess_correct += predicted[i] == truth
    majority = Counter(truth for truth, _ in by_event.elements()).most_common(1)[0][0]
    majority_confusion = Counter()
    for (truth, _), count in by_event.items():
        majority_confusion[truth, majority] += count

    drift_days = intelligence.drift.history
    final_drift = intelligence.drift.status()
    days = (stamps[-1] - stamps[0]).total_seconds() / 86400
    return {
        "split": split,
        "model": intelligence.model_name,
        "smoothing_seconds": intelligence.tau,
        "alert_limits": "adaptive (re-learned daily)" if intelligence.adaptive else "static (train split)",
        "daily_limits": limit_log,
        "excluded_as_abnormal": dict(intelligence.learner.excluded) if intelligence.learner else {},
        "sensor_faults": model.counters["faults"],
        "motion_ignored_during_fault": model.counters["motion_ignored_during_fault"],
        "confidence_threshold": intelligence.threshold,
        "motion_readings": len(stamps),
        "labelled_readings": sum(by_event.values()),
        "labelled_hours": sum(by_time.values()) / 3600,
        "per_reading": scores(by_event, CLASSES),
        "time_weighted": scores(by_time, CLASSES),
        "majority_baseline_per_reading": {"predicts": majority, **{
            key: value for key, value in scores(majority_confusion, CLASSES).items() if key != "per_class"}},
        "confusion_per_reading": {truth: {guess: by_event[truth, guess] for guess in CLASSES} for truth in CLASSES},
        "confident_predictions": {"share": sure_total / max(1, sure_total + guess_total),
                                  "accuracy": sure_correct / max(1, sure_total)},
        "guesses": {"share": guess_total / max(1, sure_total + guess_total),
                    "accuracy": guess_correct / max(1, guess_total)},
        "activity_changes_per_day": changes / days,
        "alerts": {
            "days": days,
            "raised_by_type": dict(sorted(Counter(a["alert"] for a in alerts).items())),
            "active_hours_by_type": {k: v / 3600 for k, v in sorted(active_seconds.items())},
            "log": [{"timestamp": a["timestamp"], "alert": a["alert"], "message": a["message"]} for a in alerts],
        },
        "drift": {
            "baseline_mean_confidence": intelligence.baseline["mean_confidence"],
            "daily": [{"date": d["date"], "mean_confidence": d["mean_confidence"],
                       "low_confidence_share": d["low_confidence_share"]} for d in drift_days],
            "final_status": final_drift,
        },
    }


def main():
    data, home, models = default_paths()
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--split", default="validation", choices=("train", "validation", "replay"))
    parser.add_argument("--data", type=Path, default=data)
    parser.add_argument("--models", type=Path, default=models)
    parser.add_argument("--show-alerts", type=int, default=12, help="how many alerts to list")
    args = parser.parse_args()
    batch = batch_predictions(args.data, args.split, home, args.models)
    result = evaluate(args.data, args.split, home, args.models, adaptive=True, batch=batch)
    static = evaluate(args.data, args.split, home, args.models, adaptive=False, batch=batch)
    result["alerts_with_static_limits"] = static["alerts"]
    output = args.models / f"evaluation_{args.split}.json"
    output.write_text(json.dumps(result, indent=2, default=str) + "\n", encoding="utf-8")

    reading, timed, base = result["per_reading"], result["time_weighted"], result["majority_baseline_per_reading"]
    print(f"Split: {args.split}   model: {result['model']}")
    print(f"\nActivity recognition ({result['labelled_readings']:,} labelled readings, "
          f"{result['labelled_hours']:.0f} labelled hours)")
    print(f"  {'':10}{'per reading':>34}{'weighted by time':>30}")
    print(f"  {'activity':10}{'readings':>10}{'precision':>10}{'recall':>8}{'F1':>6}"
          f"{'hours':>10}{'precision':>10}{'recall':>8}{'F1':>6}")
    for name in CLASSES:
        a, b = reading["per_class"][name], timed["per_class"][name]
        print(f"  {name:10}{a['support']:10,}{a['precision']:10.2f}{a['recall']:8.2f}{a['f1']:6.2f}"
              f"{b['support'] / 3600:10.1f}{b['precision']:10.2f}{b['recall']:8.2f}{b['f1']:6.2f}")
    print(f"  accuracy {reading['accuracy']:.1%} per reading, {timed['accuracy']:.1%} of labelled time")
    print(f"  macro-F1 {reading['macro_f1']:.3f} per reading, {timed['macro_f1']:.3f} by time "
          f"({reading['classes_present']} classes present)")
    print(f"  majority baseline (always '{base['predicts']}'): accuracy {base['accuracy']:.1%}, "
          f"macro-F1 {base['macro_f1']:.3f}")
    sure, guess = result["confident_predictions"], result["guesses"]
    print(f"  shown as certain: {sure['share']:.0%} of readings, {sure['accuracy']:.1%} correct")
    print(f"  shown as a guess: {guess['share']:.0%} of readings, {guess['accuracy']:.1%} correct")

    alerts, fixed = result["alerts"], result["alerts_with_static_limits"]
    print(f"\nAlerts over {alerts['days']:.0f} days ({result['alert_limits']} vs static limits from training)")
    print(f"  {'alert':24}{'adaptive':>10}{'static':>8}")
    for kind in sorted(set(alerts["raised_by_type"]) | set(fixed["raised_by_type"])):
        print(f"  {kind:24}{alerts['raised_by_type'].get(kind, 0):10}{fixed['raised_by_type'].get(kind, 0):8}")
    print(f"  {'total':24}{sum(alerts['raised_by_type'].values()):10}{sum(fixed['raised_by_type'].values()):8}")
    if result["daily_limits"]:
        first, last = result["daily_limits"][0], result["daily_limits"][-1]
        print(f"  night hours learned: {first['night_hours']} on {first['date']}, "
              f"{last['night_hours']} on {last['date']}")
    if result["excluded_as_abnormal"]:
        print(f"  observations not learned from (abnormal): {result['excluded_as_abnormal']}")
    print(f"  sensor faults detected: {result['sensor_faults']} "
          f"({result['motion_ignored_during_fault']} motion readings ignored)")
    print("  adaptive alerts:")
    for entry in alerts["log"][:args.show_alerts]:
        print(f"    {entry['timestamp'][:16]}  {entry['message']}")

    drift = result["drift"]["final_status"] or {}
    print(f"\nDrift: baseline confidence {result['drift']['baseline_mean_confidence']:.2f}, "
          f"last 7 days {drift.get('mean_confidence', float('nan')):.2f}, "
          f"activity-mix distance {drift.get('mix_distance_from_baseline', float('nan')):.2f}")
    print(f"  model may be outdated: {drift.get('model_may_be_outdated')}  {drift.get('reasons') or ''}")
    print(f"\nFull results written to {output}")


if __name__ == "__main__":
    main()
