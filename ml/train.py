"""Train the activity model and learn the alert limits. Run: python ml/train.py

Fits on the train split (Nov to Mar) and uses the validation split (Apr) to pick
the model and the confidence threshold. The replay split is never read here.
Writes everything the twin needs into models/.
"""

import argparse
from collections import Counter
import json
from pathlib import Path
import sys
import time

import joblib
import numpy as np
from sklearn.ensemble import HistGradientBoostingClassifier, RandomForestClassifier
from sklearn.linear_model import LogisticRegression
from sklearn.metrics import accuracy_score, f1_score, precision_recall_fscore_support
from sklearn.pipeline import make_pipeline
from sklearn.preprocessing import StandardScaler

sys.path.insert(0, str(Path(__file__).resolve().parent))
from common import Labels, default_paths, run_split  # noqa: E402
from alerts import AlertEngine, AlertLearner  # noqa: E402
from drift import baseline_from  # noqa: E402
from features import CLASSES, FeatureTracker, smooth_sequence  # noqa: E402

SEED = 0
SMOOTHING_OPTIONS = (0, 15, 30, 60, 120)   # seconds; 0 means no smoothing
TARGET_ACCURACY = 0.95       # predictions at or above the confidence threshold should be this accurate


def candidates():
    return {
        "logistic_regression": make_pipeline(
            StandardScaler(), LogisticRegression(max_iter=300, class_weight="balanced")),
        "random_forest": RandomForestClassifier(
            n_estimators=100, max_depth=20, min_samples_leaf=5, class_weight="balanced_subsample",
            n_jobs=-1, random_state=SEED),
        "gradient_boosting": HistGradientBoostingClassifier(
            max_iter=150, learning_rate=0.1, class_weight="balanced", random_state=SEED),
    }


def collect(data, split, home, on_tick=None, on_event=None):
    labels = Labels(Path(data) / split / "annotations.jsonl")
    stamps, rows, targets = [], [], []
    for stamp, vector in run_split(data, split, home, on_tick, on_event):
        stamps.append(stamp)
        rows.append(vector)
        targets.append(labels.at(stamp))
    return stamps, np.asarray(rows, dtype=np.float32), np.array([t or "" for t in targets])


def score(truth, predicted):
    precision, recall, f1, support = precision_recall_fscore_support(
        truth, predicted, labels=CLASSES, zero_division=0)
    return {"accuracy": float(accuracy_score(truth, predicted)),
            "macro_f1": float(f1_score(truth, predicted, labels=CLASSES, average="macro", zero_division=0)),
            "per_class": {name: {"precision": float(p), "recall": float(r), "f1": float(f), "support": int(n)}
                          for name, p, r, f, n in zip(CLASSES, precision, recall, f1, support)}}


def pick_threshold(confidence, correct):
    """Lowest threshold at which the confident predictions reach the target accuracy."""
    for threshold in np.arange(0.30, 0.96, 0.05):
        keep = confidence >= threshold
        if keep.sum() and correct[keep].mean() >= TARGET_ACCURACY:
            return float(round(threshold, 2)), float(keep.mean()), float(correct[keep].mean())
    return 0.95, float((confidence >= 0.95).mean()), float(correct[confidence >= 0.95].mean())


def main():
    data, home, models = default_paths()
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--data", type=Path, default=data)
    parser.add_argument("--models", type=Path, default=models)
    args = parser.parse_args()
    args.models.mkdir(parents=True, exist_ok=True)
    started = time.time()

    print("1/5 Reading the train split (Nov to Mar) and learning what is normal ...", flush=True)
    learner = AlertLearner(home)
    _, x_train_all, y_train_all = collect(
        args.data, "train", home,
        on_tick=lambda model, now, transitions: learner.tick(model, now),
        on_event=lambda model, event, transitions: learner.observe(model, event))
    limits = learner.thresholds(source="train split")
    labelled = y_train_all != ""
    x_train, y_train = x_train_all[labelled], y_train_all[labelled]

    print("2/5 Reading the validation split (Apr) and counting alerts there ...", flush=True)
    engine, alert_log = AlertEngine(home, limits), []

    def watch(model, now):
        raised, _ = engine.evaluate(model, now)
        alert_log.extend(raised)

    def on_tick(model, now, transitions):
        learner.tick(model, now, limits)
        watch(model, now)

    def on_event(model, event, transitions):
        engine.observe(model, event)
        # The learner keeps going through April, so the adaptive twin starts with recent history.
        learner.observe(model, event, limits)
        watch(model, model.now)

    stamps_val, x_val_all, y_val_all = collect(args.data, "validation", home, on_tick=on_tick, on_event=on_event)
    labelled = y_val_all != ""
    x_val, y_val = x_val_all[labelled], y_val_all[labelled]

    print(f"3/5 Comparing models on {len(y_train):,} labelled training readings, "
          f"{len(y_val):,} validation readings ...", flush=True)
    majority = Counter(y_train).most_common(1)[0][0]
    comparison = {"majority_class_baseline": {**score(y_val, np.full(len(y_val), majority)),
                                              "predicts": majority}}
    fitted = {}
    for name, model in candidates().items():
        tick = time.time()
        model.fit(x_train, y_train)
        fitted[name] = model
        comparison[name] = {**score(y_val, model.predict(x_val)), "fit_seconds": round(time.time() - tick, 1)}
        print(f"      {name:20} accuracy {comparison[name]['accuracy']:.3f}   "
              f"macro-F1 {comparison[name]['macro_f1']:.3f}", flush=True)
    print(f"      {'majority baseline':20} accuracy {comparison['majority_class_baseline']['accuracy']:.3f}   "
          f"macro-F1 {comparison['majority_class_baseline']['macro_f1']:.3f}")
    best = max(fitted, key=lambda name: comparison[name]["macro_f1"])
    model = fitted[best]
    classes = list(model.classes_)

    print(f"4/5 Selected {best}. Choosing smoothing, the confidence threshold and the drift baseline ...",
          flush=True)
    # Smoothing runs over every motion reading in time order, labelled or not, as it does live.
    raw = model.predict_proba(x_val_all)
    smoothing = {}
    for tau in SMOOTHING_OPTIONS:
        smoothed = np.asarray(smooth_sequence(stamps_val, raw, tau))
        smoothing[tau] = score(y_val, np.array(classes)[smoothed[labelled].argmax(axis=1)])
        print(f"      smoothing {tau:3d} s        accuracy {smoothing[tau]['accuracy']:.3f}   "
              f"macro-F1 {smoothing[tau]['macro_f1']:.3f}", flush=True)
    tau = max(SMOOTHING_OPTIONS, key=lambda option: smoothing[option]["macro_f1"])
    all_probabilities = np.asarray(smooth_sequence(stamps_val, raw, tau))
    all_labels = np.array(classes)[all_probabilities.argmax(axis=1)]
    threshold, coverage, accuracy_above = pick_threshold(
        all_probabilities[labelled].max(axis=1), all_labels[labelled] == y_val)
    baseline = baseline_from(zip(stamps_val, all_labels, all_probabilities.max(axis=1).tolist()), threshold)

    importance = None
    if hasattr(model, "feature_importances_"):
        names = FeatureTracker(home).names
        order = np.argsort(model.feature_importances_)[::-1][:15]
        importance = [{"feature": names[i], "importance": float(model.feature_importances_[i])} for i in order]

    print("5/5 Saving ...", flush=True)
    joblib.dump({"model": model, "classes": classes, "name": best, "confidence_threshold": threshold,
                 "smoothing_seconds": tau, "feature_names": FeatureTracker(home).names}, args.models / "activity_model.joblib")
    (args.models / "alert_thresholds.json").write_text(json.dumps(limits, indent=2) + "\n", encoding="utf-8")
    joblib.dump(learner.compact(), args.models / "alert_learner.joblib")
    (args.models / "drift_baseline.json").write_text(json.dumps(baseline, indent=2) + "\n", encoding="utf-8")
    report = {
        "trained_on": "train split (2010-11-04 to 2011-03-31)",
        "selected_on": "validation split (2011-04-01 to 2011-04-30)",
        "classes": CLASSES,
        "labelled_training_readings": int(len(y_train)),
        "labelled_validation_readings": int(len(y_val)),
        "training_class_counts": {k: int(v) for k, v in sorted(Counter(y_train).items())},
        "comparison_on_validation": comparison,
        "selected_model": best,
        "smoothing_on_validation": {str(option): {"accuracy": smoothing[option]["accuracy"],
                                                  "macro_f1": smoothing[option]["macro_f1"]}
                                    for option in SMOOTHING_OPTIONS},
        "selected_smoothing_seconds": tau,
        "selected_model_with_smoothing": smoothing[tau],
        "confidence_threshold": {"value": threshold, "share_of_predictions_at_or_above": coverage,
                                 "accuracy_at_or_above": accuracy_above, "target_accuracy": TARGET_ACCURACY},
        "top_features": importance,
        "alerts_raised_on_validation": dict(sorted(Counter(a["type"] for a in alert_log).items())),
        "validation_days": baseline["days"],
    }
    (args.models / "training_report.json").write_text(json.dumps(report, indent=2) + "\n", encoding="utf-8")

    print(f"\nDone in {time.time() - started:.0f} s. Model: {best}, smoothing {tau} s.")
    print(f"Predictions with confidence >= {threshold:.2f} are shown as certain "
          f"({coverage:.0%} of validation readings, {accuracy_above:.1%} of them correct). "
          f"The rest are shown as a guess.")
    print(f"Alerts on the validation month: {report['alerts_raised_on_validation'] or 'none'}")
    print(f"Files written to {args.models}/")


if __name__ == "__main__":
    main()
