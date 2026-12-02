"""Shared helpers: run a prepared split through the home model and collect features and labels."""

import bisect
from datetime import datetime, timedelta
import gzip
import json
from pathlib import Path
import sys

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "twin"))
from features import ACTIVITY_CLASS, FeatureTracker  # noqa: E402
from model import HomeModel, load_home  # noqa: E402

TICK = timedelta(seconds=30)


class Labels:
    """Look up the annotated class at a moment. Unlabelled and ambiguous moments give None."""

    def __init__(self, annotation_path):
        intervals = []
        for line in Path(annotation_path).open(encoding="utf-8"):
            episode = json.loads(line)
            if episode["activity"] in ACTIVITY_CLASS:
                intervals.append((datetime.fromisoformat(episode["start"]),
                                  datetime.fromisoformat(episode["end"]),
                                  ACTIVITY_CLASS[episode["activity"]]))
        intervals.sort()
        self.intervals = intervals
        self.starts = [left for left, _, _ in intervals]

    def span(self, stamp):
        """Return (class, end of the annotated episode), or (None, None)."""
        index = bisect.bisect_right(self.starts, stamp)
        found = {(label, right) for left, right, label in self.intervals[max(0, index - 6):index]
                 if left <= stamp <= right}
        if len({label for label, _ in found}) != 1:
            return None, None
        return min(found, key=lambda item: item[1])

    def at(self, stamp):
        return self.span(stamp)[0]


def read_events(directory):
    with gzip.open(Path(directory) / "events.jsonl.gz", "rt", encoding="utf-8") as stream:
        for line in stream:
            yield json.loads(line)


def start_model(home, directory):
    model = HomeModel(home)
    model.load_initial_state(json.loads((Path(directory) / "initial_state.json").read_text(encoding="utf-8")))
    return model


def run_split(data, split, home, on_tick=None, on_event=None):
    """Replay a split through the home model without a broker.

    Yields (timestamp, feature vector) at every motion ON. ``on_tick(model, now, transitions)``
    is called every 30 s of dataset time and ``on_event(model, event, transitions)`` after
    every reading, so alert code can follow along.
    """
    directory = Path(data) / split
    model = start_model(home, directory)
    tracker = FeatureTracker(home)
    previous = model.now
    for event in read_events(directory):
        stamp = datetime.fromisoformat(event["timestamp"])
        while previous + TICK < stamp:
            previous += TICK
            transitions = model.tick(previous)
            if on_tick:
                on_tick(model, previous, transitions)
        previous = stamp
        transitions = model.apply(event)
        if on_event:
            on_event(model, event, transitions)
        if event["value"] is None:
            continue
        if model.fault["active"] and event["sensor_type"] == "motion":
            continue          # same rule as the live twin: motion during a sensor fault is not used
        vector = tracker.update(event["sensor_id"], event["value"], stamp,
                                model.resident["room"], model.resident["since"])
        if vector is not None:
            yield stamp, vector


def build_dataset(data, split, home):
    """Return (timestamps, X, y) with y None where there is no single annotated class."""
    labels = Labels(Path(data) / split / "annotations.jsonl")
    stamps, rows, targets = [], [], []
    for stamp, vector in run_split(data, split, home):
        stamps.append(stamp)
        rows.append(vector)
        targets.append(labels.at(stamp))
    return stamps, rows, targets


def default_paths():
    return ROOT / "data" / "aruba", load_home(ROOT / "config" / "home.json"), ROOT / "models"
