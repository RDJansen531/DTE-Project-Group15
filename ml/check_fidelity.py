"""Does the twin's state match the real recording? Run: python ml/check_fidelity.py

The twin's sensor, door and temperature state is compared with the original,
uncleaned CASAS file (data/aruba/raw/aruba.txt) at random moments of a split.
The raw file is parsed here independently of the preparation script, so this
checks the whole chain: raw file -> preparation -> replay order -> home model.

At each moment, the expected value of every sensor is its last reading in the
raw file before that moment. Differences are classified:
  match       the twin holds exactly the raw value
  cleaning    the raw value was deliberately changed by preparation (CLOSED -> CLOSE,
              or an unreadable value, for which the twin keeps the last valid one)
  mismatch    anything else: a real fidelity error
"""

import argparse
import bisect
from collections import Counter, defaultdict
from datetime import datetime, timedelta
import json
from pathlib import Path
import random
import sys

sys.path.insert(0, str(Path(__file__).resolve().parent))
from common import default_paths, read_events, start_model  # noqa: E402

DOOR_ALIAS = {"CLOSED": "CLOSE"}


def parse_raw(path, sensors):
    """sensor -> sorted list of (timestamp, raw token). Duplicate rows collapse when sorted."""
    readings = defaultdict(list)
    for line in Path(path).open(encoding="utf-8", errors="replace"):
        fields = line.split()
        if len(fields) < 4 or fields[2] not in sensors:
            continue
        readings[fields[2]].append((datetime.fromisoformat(fields[0] + "T" + fields[1]), fields[3]))
    for values in readings.values():
        values.sort(key=lambda item: item[0])
    return readings


def clean(kind, token):
    """The value a correct pipeline would keep for this raw token, or None if unreadable."""
    if kind == "motion":
        return token if token in ("ON", "OFF") else None
    if kind == "door":
        token = DOOR_ALIAS.get(token, token)
        return token if token in ("OPEN", "CLOSE") else None
    try:
        value = float(token)
    except ValueError:
        return None
    return value if -20 <= value <= 60 and (value * 2).is_integer() else None


def expected(readings, times, kind, moment):
    """(last raw token before moment, last readable value before moment)."""
    index = bisect.bisect_left(times, moment) - 1
    if index < 0:
        return None, None
    raw = readings[index][1]
    while index >= 0:
        value = clean(kind, readings[index][1])
        if value is not None:
            return raw, value
        index -= 1
    return raw, None


def check(data, split, home, samples, seed):
    layout = home["sensors"]
    raw = parse_raw(Path(data) / "raw" / "aruba.txt", set(layout))
    times = {sensor: [t for t, _ in readings] for sensor, readings in raw.items()}
    manifest = json.loads((Path(data) / "manifest.json").read_text(encoding="utf-8"))
    bounds = manifest["splits"][split]
    start, end = (datetime.fromisoformat(bounds["start_inclusive"]), datetime.fromisoformat(bounds["end_exclusive"]))
    generator = random.Random(seed)
    span = (end - start).total_seconds()
    moments = sorted([start] + [start + timedelta(seconds=generator.uniform(0, span)) for _ in range(samples - 1)])

    model = start_model(home, Path(data) / split)
    results, examples = Counter(), []
    by_type = defaultdict(Counter)
    index = 0

    def compare(moment):
        model.tick(moment)
        for sensor, info in layout.items():
            kind = info["sensor_type"]
            token, wanted = expected(raw[sensor], times[sensor], kind, moment)
            have = model.sensors[sensor]["value"]
            if token is None:
                outcome = "match" if have is None else "mismatch"
            elif have != wanted:
                outcome = "mismatch"
            elif clean(kind, token) is not None and token not in DOOR_ALIAS:
                outcome = "match"
            else:
                outcome = "cleaning"      # unreadable last token, or the CLOSED spelling
            if outcome == "mismatch" and len(examples) < 10:
                examples.append({"moment": moment.isoformat(), "sensor": sensor,
                                 "raw": token, "expected": wanted, "twin": have})
            results[outcome] += 1
            by_type[kind][outcome] += 1

    for event in read_events(Path(data) / split):
        stamp = datetime.fromisoformat(event["timestamp"])
        while index < len(moments) and moments[index] <= stamp:
            compare(moments[index])
            index += 1
        model.apply(event)
    while index < len(moments):
        compare(moments[index])
        index += 1

    checks = sum(results.values())
    return {
        "split": split, "moments": len(moments), "seed": seed, "checks": checks,
        "match": results["match"], "explained_by_cleaning": results["cleaning"], "mismatch": results["mismatch"],
        "fidelity": (results["match"] + results["cleaning"]) / checks,
        "by_sensor_type": {kind: dict(counts) for kind, counts in sorted(by_type.items())},
        "mismatch_examples": examples,
    }


def main():
    data, home, models = default_paths()
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--split", default="replay", choices=("train", "validation", "replay"))
    parser.add_argument("--samples", type=int, default=1000, help="random moments to check")
    parser.add_argument("--seed", type=int, default=7)
    parser.add_argument("--data", type=Path, default=data)
    args = parser.parse_args()
    result = check(args.data, args.split, home, args.samples, args.seed)
    models.mkdir(exist_ok=True)
    (models / f"fidelity_{args.split}.json").write_text(json.dumps(result, indent=2) + "\n", encoding="utf-8")
    print(f"State fidelity on the {args.split} split: {result['moments']} random moments x 39 sensors "
          f"= {result['checks']:,} checks against the raw CASAS file")
    print(f"  exact match            {result['match']:7,}")
    print(f"  explained by cleaning  {result['explained_by_cleaning']:7,}")
    print(f"  mismatch               {result['mismatch']:7,}")
    print(f"  fidelity               {result['fidelity']:.2%}")
    for kind, counts in result["by_sensor_type"].items():
        print(f"    {kind:12} {counts}")
    for example in result["mismatch_examples"]:
        print(f"  mismatch: {example}")


if __name__ == "__main__":
    main()
