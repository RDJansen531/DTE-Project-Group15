"""The digital twin service: keeps the home model in step with the sensor streams.

It subscribes to every sensor topic, updates the model and publishes
  aruba/twin/state    the complete current state (retained)
  aruba/twin/events   one message per transition (room entered, door opened, ...)

Start it before replay.py. It sets up the initial situation by itself when a
replay announces its start time.
"""

import argparse
from datetime import datetime, timedelta
import gzip
import json
import os
from pathlib import Path
import sys
import threading
import time

sys.path.insert(0, str(Path(__file__).resolve().parent))
from model import HomeModel, load_home  # noqa: E402

ROOT = Path(__file__).resolve().parents[1]
STATUS_TOPIC = "aruba/replay/status"
STATE_TOPIC = "aruba/twin/state"
EVENTS_TOPIC = "aruba/twin/events"
TWIN_STATUS_TOPIC = "aruba/twin/status"


def build_initial_model(home, data, split, start, on_event=None):
    """Initial situation at dataset time ``start``.

    Load the snapshot taken at the split start, then apply the recorded readings
    between the split start and ``start`` so every sensor, door and room is current.
    """
    model = HomeModel(home)
    directory = data / split
    model.load_initial_state(json.loads((directory / "initial_state.json").read_text(encoding="utf-8")))
    applied = 0
    if start > model.now:
        with gzip.open(directory / "events.jsonl.gz", "rt", encoding="utf-8") as stream:
            for line in stream:
                event = json.loads(line)
                if datetime.fromisoformat(event["timestamp"]) >= start:
                    break
                model.apply(event)
                if on_event:
                    on_event(model, event)
                applied += 1
    model.tick(start)
    for key in model.counters:      # count only what happens during the replay itself
        model.counters[key] = 0
    return model, applied


class Twin:
    def __init__(self, home, data, publish, clock=time.monotonic, log=print, intelligence=None):
        self.home, self.data, self.publish, self.clock, self.log = home, data, publish, clock, log
        self.intelligence = intelligence      # activity recognition, alerts and drift (Step 4)
        self.lock = threading.Lock()
        self.model = HomeModel(home)
        self.speed, self.end = None, None
        self.anchor = None            # (dataset time, wall time) of the latest known moment
        self.dirty = False
        self.last_state_publish = 0.0

    def on_status(self, status):
        with self.lock:
            if status.get("state") == "running":
                start = datetime.fromisoformat(status["dataset_start"])
                warm = None
                if self.intelligence:
                    self.intelligence.reset()
                    warm = self.intelligence.warm
                self.model, applied = build_initial_model(self.home, self.data, status["split"], start, warm)
                self.speed = float(status["speed"])
                self.end = datetime.fromisoformat(status["dataset_end"])
                self.anchor = (start, self.clock())
                resident = self.model.snapshot()["resident"]
                self.log(f"Replay started at dataset time {start.isoformat()} ({self.speed:g}x). "
                         f"Initial situation built from the snapshot plus {applied:,} earlier readings: "
                         f"resident {resident['presence']}, room {resident['room_name']}.")
                self.dirty = True
            elif status.get("state") == "paused" and self.speed is not None:
                self.paused_speed, self.speed = self.speed, None      # freeze dataset time
                self.log(f"Replay paused at dataset time {self.model.now.isoformat()[:19]}.")
                self.dirty = True
            elif status.get("state") == "resumed" and getattr(self, "paused_speed", None):
                self.speed, self.paused_speed = self.paused_speed, None
                self.anchor = (self.model.now, self.clock())          # carry on from where it froze
                self.log("Replay resumed.")
            elif self.speed is not None or getattr(self, "paused_speed", None):
                self.log(f"Replay {status.get('state')}: {status.get('published', '?')} readings published, "
                         f"{self.model.counters['events']} applied by the twin.")
                self.speed = self.paused_speed = None     # stop the clock, keep the last state
                self.dirty = True

    def on_sensor(self, event):
        with self.lock:
            stamp = datetime.fromisoformat(event["timestamp"])
            self.anchor = (stamp, self.clock())
            transitions = self.model.apply(event)
            if self.intelligence:
                transitions += self.intelligence.on_event(self.model, event)
            self._emit(transitions)
            self.dirty = True

    def step(self, min_interval=0.2, max_interval=1.0):
        """Called regularly: lets dataset time pass and publishes the state when needed."""
        with self.lock:
            wall = self.clock()
            if self.speed and self.anchor:
                estimate = self.anchor[0] + timedelta(seconds=(wall - self.anchor[1]) * self.speed)
                transitions = self.model.tick(min(estimate, self.end))
                if self.intelligence:
                    transitions += self.intelligence.on_tick(self.model, self.model.now)
                if transitions:
                    self._emit(transitions)
                    self.dirty = True
            since = wall - self.last_state_publish
            if (self.dirty and since >= min_interval) or (self.speed and since >= max_interval):
                self.publish(STATE_TOPIC, self.model.snapshot(), retain=True)
                self.last_state_publish, self.dirty = wall, False

    def _emit(self, transitions):
        for transition in transitions:
            self.publish(EVENTS_TOPIC, transition, retain=False)
            if transition["type"] not in ("sensor_invalid_reading", "room_entered"):
                details = ", ".join(f"{k}={v}" for k, v in transition.items() if k not in ("type", "timestamp"))
                self.log(f"{transition['timestamp'][:19]}  {transition['type']:18} {details}")


def main():
    parser = argparse.ArgumentParser(description=__doc__,
                                     formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--data", type=Path, default=ROOT / "data" / "aruba")
    parser.add_argument("--home", type=Path, default=ROOT / "config" / "home.json")
    parser.add_argument("--models", type=Path, default=ROOT / "models",
                        help="directory written by ml/train.py")
    parser.add_argument("--host", default=os.environ.get("MQTT_HOST", "localhost"))
    parser.add_argument("--port", type=int, default=int(os.environ.get("MQTT_PORT", "1883")))
    parser.add_argument("--topic-prefix", default="aruba/sensors")
    args = parser.parse_args()

    home = load_home(args.home)
    try:
        from intelligence import Intelligence
        intelligence = Intelligence(home, args.models)
        print(f"Activity model loaded: {intelligence.model_name}, "
              f"{len(intelligence.classes)} activities, alerts and drift monitoring on.")
    except (ImportError, FileNotFoundError) as error:
        intelligence = None
        print(f"Running without machine learning ({error}). Run: python ml/train.py")

    try:
        import paho.mqtt.client as mqtt
    except ImportError:
        sys.exit("paho-mqtt is missing. Run: pip install -r requirements.txt")

    client = mqtt.Client(mqtt.CallbackAPIVersion.VERSION2, client_id="aruba-twin")

    def publish(topic, payload, retain):
        client.publish(topic, json.dumps(payload, separators=(",", ":")), qos=1, retain=retain)

    twin = Twin(home, args.data, publish, intelligence=intelligence)

    def on_connect(client, userdata, flags, reason_code, properties):
        client.subscribe([(STATUS_TOPIC, 1), (f"{args.topic_prefix}/#", 1)])
        # Tell the replay (and the dashboard) that the twin is listening.
        client.publish(TWIN_STATUS_TOPIC, json.dumps({"state": "ready"}), qos=1, retain=True)

    def on_message(client, userdata, message):
        payload = json.loads(message.payload)
        if message.topic == STATUS_TOPIC:
            twin.on_status(payload)
        else:
            twin.on_sensor(payload)

    client.on_connect, client.on_message = on_connect, on_message
    client.will_set(TWIN_STATUS_TOPIC, json.dumps({"state": "offline"}), qos=1, retain=True)
    try:
        client.connect(args.host, args.port, keepalive=60)
    except OSError as error:
        sys.exit(f"Cannot reach the MQTT broker at {args.host}:{args.port} ({error}). Is Mosquitto running?")
    client.loop_start()
    print("Twin is listening. Start replay.py in another terminal. Press Ctrl+C to stop.", flush=True)
    try:
        while True:
            twin.step()
            time.sleep(0.05)
    except KeyboardInterrupt:
        pass
    client.publish(TWIN_STATUS_TOPIC, json.dumps({"state": "offline"}), qos=1, retain=True).wait_for_publish(timeout=5)
    client.loop_stop()
    client.disconnect()


if __name__ == "__main__":
    main()
