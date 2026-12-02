"""Drift monitoring: is the activity model still seeing what it saw when it was tuned?

Each dataset day is summarised by the model's mean confidence, the share of
low-confidence predictions and the mix of predicted activities. The last seven
days are compared with a baseline measured on the validation month.
"""

from collections import Counter, deque

WINDOW_DAYS = 7
MIN_DAYS = 3                  # no verdict before this many days were seen
CONFIDENCE_DROP_STD = 2.0     # flag when weekly confidence is this many daily std below baseline
MIN_DAILY_STD = 0.02          # never treat day-to-day confidence as steadier than this
MIX_MARGIN = 1.5              # flag when the activity mix is this much further off than ever in validation


def mix_distance(first, second):
    """Total variation distance between two activity mixes (0 = identical, 1 = disjoint)."""
    return 0.5 * sum(abs(first.get(key, 0.0) - second.get(key, 0.0)) for key in set(first) | set(second))


class DayStats:
    def __init__(self):
        self.count, self.confidence, self.low, self.labels = 0, 0.0, 0, Counter()


def summarise(days):
    count = sum(day.count for day in days)
    if not count:
        return None
    labels = Counter()
    for day in days:
        labels.update(day.labels)
    return {"predictions": count,
            "mean_confidence": sum(day.confidence for day in days) / count,
            "low_confidence_share": sum(day.low for day in days) / count,
            "activity_mix": {label: number / count for label, number in sorted(labels.items())}}


class DriftMonitor:
    def __init__(self, baseline=None, threshold=0.5):
        self.baseline, self.threshold = baseline, threshold
        self.days = deque(maxlen=WINDOW_DAYS)     # (date, DayStats)
        self.history = []                         # one summary per finished day

    def add(self, stamp, label, confidence):
        date = stamp.date().isoformat()
        if not self.days or self.days[-1][0] != date:
            if self.days:
                self.history.append({"date": self.days[-1][0], **summarise([self.days[-1][1]])})
            self.days.append((date, DayStats()))
        day = self.days[-1][1]
        day.count += 1
        day.confidence += confidence
        day.low += confidence < self.threshold
        day.labels[label] += 1

    def status(self):
        window = summarise([day for _, day in self.days])
        if not window:
            return None
        result = {"days_in_window": len(self.days), **window, "model_may_be_outdated": False, "reasons": []}
        if not self.baseline or len(self.days) < MIN_DAYS:
            return result
        base = self.baseline
        result["mix_distance_from_baseline"] = mix_distance(window["activity_mix"], base["activity_mix"])
        result["baseline_mean_confidence"] = base["mean_confidence"]
        floor = base["mean_confidence"] - CONFIDENCE_DROP_STD * base["daily_confidence_std"]
        if window["mean_confidence"] < floor:
            result["reasons"].append(
                f"7-day confidence {window['mean_confidence']:.2f} is below the expected floor {floor:.2f}")
        limit = MIX_MARGIN * base["max_weekly_mix_distance"]
        if result["mix_distance_from_baseline"] > limit:
            result["reasons"].append(
                f"activity mix differs from the baseline by {result['mix_distance_from_baseline']:.2f} "
                f"(limit {limit:.2f})")
        result["model_may_be_outdated"] = bool(result["reasons"])
        return result


def baseline_from(predictions, threshold):
    """Build the baseline from (timestamp, label, confidence) tuples of the validation month."""
    monitor, weekly = DriftMonitor(threshold=threshold), []
    overall = DayStats()
    for stamp, label, confidence in predictions:
        monitor.add(stamp, label, confidence)
        overall.count += 1
        overall.confidence += confidence
        overall.low += confidence < threshold
        overall.labels[label] += 1
    monitor.history.append({"date": monitor.days[-1][0], **summarise([monitor.days[-1][1]])})
    base = summarise([overall])
    daily = [day["mean_confidence"] for day in monitor.history]
    mean = sum(daily) / len(daily)
    spread = (sum((value - mean) ** 2 for value in daily) / max(1, len(daily) - 1)) ** 0.5
    base["daily_confidence_std"] = max(spread, MIN_DAILY_STD)
    # How far a single week inside the validation month strays from the month as a whole.
    for start in range(0, max(1, len(monitor.history) - WINDOW_DAYS + 1)):
        days = monitor.history[start:start + WINDOW_DAYS]
        total = sum(day["predictions"] for day in days)
        mix = Counter()
        for day in days:
            for label, share in day["activity_mix"].items():
                mix[label] += share * day["predictions"] / total
        weekly.append(mix_distance(mix, base["activity_mix"]))
    base["max_weekly_mix_distance"] = max(max(weekly), 0.05)
    base["days"] = len(monitor.history)
    return base
