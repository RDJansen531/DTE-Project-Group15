"""Replay prepared Aruba sensor events to an MQTT broker at a configurable speed.

Every physical sensor publishes to its own topic (``aruba/sensors/<sensor_id>``)
and every reading is its own message. A reading with dataset timestamp ``T`` is
published at wall-clock time ``t0 + (T - T0) / speed``.
"""

import argparse
from collections import Counter
from datetime import datetime
import gzip
import json
import os
from pathlib import Path
import signal
import statistics
import sys
import threading
import time


ROOT = Path(__file__).resolve().parents[1]
STATUS_TOPIC = "aruba/replay/status"
CONTROL_TOPIC = "aruba/replay/control"
TWIN_STATUS_TOPIC = "aruba/twin/status"


def read_events(path, start, end):
    """Yield (timestamp, event) for start <= timestamp < end, in file order."""
    with gzip.open(path, "rt", encoding="utf-8") as stream:
        for line in stream:
            event = json.loads(line)
            timestamp = datetime.fromisoformat(event["timestamp"])
            if timestamp < start:
                continue
            if timestamp >= end:
                break
            yield timestamp, event


def schedule(events, t_zero, speed, wall_zero):
    """Yield (deadline, event). Deadlines are absolute, so errors never accumulate."""
    for timestamp, event in events:
        yield wall_zero + (timestamp - t_zero).total_seconds() / speed, event


class Control:
    """Pause, resume and restart requests, from the dashboard or a test.

    Time spent paused is added to every later deadline, so the cadence after a
    pause is exactly the cadence before it.
    """

    def __init__(self, clock=time.monotonic):
        self.clock = clock
        self.lock = threading.Lock()
        self.paused_at = None
        self.paused_total = 0.0
        self.restart = False

    def command(self, name):
        """Apply a command. Returns the new replay state, or None if nothing changed."""
        with self.lock:
            if name == "pause" and self.paused_at is None:
                self.paused_at = self.clock()
                return "paused"
            if name in ("resume", "play") and self.paused_at is not None:
                self.paused_total += self.clock() - self.paused_at
                self.paused_at = None
                return "running"
            if name == "restart":
                self.restart = True
                return "restarting"
        return None

    @property
    def paused(self):
        return self.paused_at is not None

    def offset(self):
        with self.lock:
            current = self.clock() - self.paused_at if self.paused_at is not None else 0.0
            return self.paused_total + current

    def reset(self):
        with self.lock:
            self.paused_at, self.paused_total, self.restart = None, 0.0, False


def run(events, publish, t_zero, speed, clock=time.monotonic, sleep=time.sleep,
        report_every=5.0, stop=lambda: False, control=None):
    """Publish each event at its deadline. Returns counts and lateness statistics.

    With a ``control``, publishing halts while paused and ``stop`` is also true
    once a restart is requested.
    """
    wall_zero = clock()
    lateness, by_type, topics = [], Counter(), set()
    next_report, last_timestamp = wall_zero + report_every, None
    offset = control.offset if control else (lambda: 0.0)
    halted = (lambda: stop() or control.restart) if control else stop
    for deadline, event in schedule(events, t_zero, speed, wall_zero):
        if halted():
            break
        wait = deadline + offset() - clock()
        while wait > 0 or (control and control.paused):
            # Sleep in short slices so Ctrl+C, pause and progress reports stay responsive.
            sleep(min(wait, 0.25) if wait > 0 else 0.1)
            if halted():
                break
            now = clock()
            if now >= next_report and not (control and control.paused):
                print(f"  waiting, dataset time {last_timestamp or t_zero.isoformat()}, "
                      f"{len(lateness):,} published", flush=True)
                next_report = now + report_every
            wait = deadline + offset() - now
        if halted():
            break
        topics.add(publish(event))
        now = clock()
        lateness.append(now - (deadline + offset()))
        by_type[event["sensor_type"]] += 1
        last_timestamp = event["timestamp"]
        if now >= next_report:
            print(f"  dataset time {last_timestamp}, {len(lateness):,} published, "
                  f"currently {lateness[-1] * 1000:.1f} ms late", flush=True)
            next_report = now + report_every
    return {
        "published": len(lateness),
        "by_sensor_type": dict(sorted(by_type.items())),
        "distinct_topics": len(topics),
        "last_dataset_timestamp": last_timestamp,
        "wall_seconds": clock() - wall_zero,
        "paused_seconds": offset(),
        "lateness_ms": summarize(lateness),
    }


def summarize(lateness):
    if not lateness:
        return None
    ordered = sorted(lateness)
    pick = lambda fraction: ordered[min(len(ordered) - 1, int(fraction * len(ordered)))] * 1000
    return {"mean": statistics.fmean(ordered) * 1000, "p50": pick(0.50),
            "p99": pick(0.99), "max": ordered[-1] * 1000}


def connect(host, port, client_id):
    try:
        import paho.mqtt.client as mqtt
    except ImportError:
        sys.exit("paho-mqtt is missing. Run: pip install -r requirements.txt")
    client = mqtt.Client(mqtt.CallbackAPIVersion.VERSION2, client_id=client_id)
    try:
        client.connect(host, port, keepalive=60)
    except OSError as error:
        sys.exit(f"Cannot reach the MQTT broker at {host}:{port} ({error}). Is Mosquitto running?")
    client.loop_start()
    return client


def wait_for_twin(client, timeout):
    """Block until the twin announces it is listening, so it misses no reading."""
    import threading
    ready = threading.Event()

    def on_message(client, userdata, message):
        if json.loads(message.payload).get("state") == "ready":
            ready.set()

    client.on_message = on_message
    client.subscribe(TWIN_STATUS_TOPIC, qos=1)
    print(f"Waiting up to {timeout:g} s for the twin ...", flush=True)
    if not ready.wait(timeout):
        print("The twin did not report ready. Starting anyway.", flush=True)
    client.unsubscribe(TWIN_STATUS_TOPIC)


def main():
    parser = argparse.ArgumentParser(description=__doc__,
                                     formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--data", type=Path, default=ROOT / "data" / "aruba",
                        help="prepared dataset directory")
    parser.add_argument("--split", default="replay", choices=("train", "validation", "replay"))
    parser.add_argument("--start", type=datetime.fromisoformat,
                        help="dataset time to start at, e.g. 2011-05-01T07:00:00 (default: split start)")
    parser.add_argument("--end", type=datetime.fromisoformat,
                        help="dataset time to stop before (default: split end)")
    parser.add_argument("--speed", type=float, default=60.0,
                        help="replay multiplier: 1 is real time, 60 plays one hour per minute")
    parser.add_argument("--host", default=os.environ.get("MQTT_HOST", "localhost"))
    parser.add_argument("--port", type=int, default=int(os.environ.get("MQTT_PORT", "1883")))
    parser.add_argument("--wait-for-twin", type=float, default=0, metavar="SECONDS",
                        help="wait up to this long for the twin to report ready before starting")
    parser.add_argument("--topic-prefix", default="aruba/sensors")
    parser.add_argument("--qos", type=int, default=1, choices=(0, 1))
    parser.add_argument("--max-events", type=int, help="stop after this many events (for quick tests)")
    parser.add_argument("--dry-run", action="store_true",
                        help="keep the timing but print instead of publishing (no broker needed)")
    parser.add_argument("--exit-when-done", action="store_true",
                        help="exit at the end instead of waiting for a Restart from the dashboard")
    args = parser.parse_args()
    if args.speed <= 0:
        parser.error("--speed must be positive")

    manifest = json.loads((args.data / "manifest.json").read_text(encoding="utf-8"))
    split = manifest["splits"][args.split]
    split_start = datetime.fromisoformat(split["start_inclusive"])
    split_end = datetime.fromisoformat(split["end_exclusive"])
    start, end = args.start or split_start, args.end or split_end
    if not split_start <= start < end <= split_end:
        parser.error(f"--start/--end must lie inside the {args.split} split "
                     f"({split_start.isoformat()} to {split_end.isoformat()})")

    def load_events():
        events = read_events(args.data / args.split / "events.jsonl.gz", start, end)
        if args.max_events:
            events = (pair for pair, _ in zip(events, range(args.max_events)))
        return events

    stopping = threading.Event()
    signal.signal(signal.SIGINT, lambda *_: stopping.set())
    status = {"split": args.split, "dataset_start": start.isoformat(),
              "dataset_end": end.isoformat(), "speed": args.speed}
    control = Control()

    if args.dry_run:
        client = None
        def publish(event):
            topic = f"{args.topic_prefix}/{event['sensor_id']}"
            print(f"{topic} {json.dumps(event, separators=(',', ':'))}")
            return topic

        def announce(state, **extra):
            pass
    else:
        client = connect(args.host, args.port, "aruba-replay")
        if args.wait_for_twin:
            wait_for_twin(client, args.wait_for_twin)

        def announce(state, **extra):
            # Retained, so consumers that join late still learn the replay's state and time mapping.
            return client.publish(STATUS_TOPIC, json.dumps({**status, "state": state, **extra}),
                                  qos=1, retain=True)

        def on_control(client, userdata, message):
            try:
                name = json.loads(message.payload).get("command")
            except (ValueError, AttributeError):
                return
            new_state = control.command(name)
            if new_state in ("paused", "running"):
                announce(new_state if new_state == "paused" else "resumed")
                print(f"  {'paused' if new_state == 'paused' else 'resumed'} by the dashboard", flush=True)
            elif new_state == "restarting":
                print("  restart requested by the dashboard", flush=True)

        client.on_message = on_control
        client.subscribe(CONTROL_TOPIC, qos=1)

        def publish(event):
            topic = f"{args.topic_prefix}/{event['sensor_id']}"
            client.publish(topic, json.dumps(event, separators=(",", ":")), qos=args.qos)
            return topic

    while True:
        control.reset()
        announce("running")
        print(f"Replaying {args.split} from {start.isoformat()} to {end.isoformat()} at {args.speed:g}x"
              f"{' (dry run)' if args.dry_run else f' to {args.host}:{args.port}'}", flush=True)
        result = run(load_events(), publish, start, args.speed, stop=stopping.is_set, control=control)
        if control.restart and not stopping.is_set():
            print("Restarting from the beginning.", flush=True)
            continue
        state = "interrupted" if stopping.is_set() else "finished"
        if client:
            announce(state, **result).wait_for_publish(timeout=30)
        print(f"Replay {state}.")
        print(json.dumps(result, indent=2), flush=True)
        if state == "interrupted" or not client or args.exit_when_done:
            break
        print("Waiting: press Restart on the dashboard to play again, or Ctrl+C to quit.", flush=True)
        while not stopping.is_set() and not control.restart:
            time.sleep(0.2)
        if stopping.is_set():
            break
        print("Restarting from the beginning.", flush=True)

    if client:
        client.loop_stop()
        client.disconnect()


if __name__ == "__main__":
    main()
