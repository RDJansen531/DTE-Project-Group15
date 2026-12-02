"""Alerts for caregivers and operators, with limits learned from observed behaviour.

``AlertLearner`` watches the home model and keeps daily summaries of what is
normal for this resident and this home. ``thresholds()`` turns any range of days
into alert limits, so the limits can be learned once from the training months
(static) or re-learned every day from the most recent weeks (adaptive, which
handles drift). Observations that broke the limits in force at the time are not
learned from, so a problem is not absorbed into "normal". No alert uses activity
labels.

``AlertEngine`` compares the live state with the limits.
"""

from collections import Counter, defaultdict, deque
from datetime import datetime, timedelta

HOUR = 3600.0
SLEEP_ROOMS = ("bedroom", "ensuite")
# Design choices (not fitted to data): how far beyond "normal" something must be.
INACTIVITY_MARGIN = 1.5        # times the longest silence seen for that room and part of day
INACTIVITY_FLOOR = 30 * 60.0   # never alert before 30 minutes
DOOR_MARGIN = 3.0              # times the 99th percentile of that door's open durations
DOOR_FLOOR = 10 * 60.0
TEMPERATURE_MARGIN = 2.0       # degrees beyond the 0.1th and 99.9th percentile
SILENT_MARGIN = 2.0            # times the longest gap between that sensor's readings
SILENT_FLOOR = 24 * HOUR
STUCK_MARGIN = 5.0             # times the 99.9th percentile of that sensor's ON durations
STUCK_FLOOR = 10 * 60.0
INVALID_HOLD = timedelta(hours=1)   # an unreadable value stays reported this long
NIGHT_BED_SHARE = 0.95         # an hour counts as night if the resident is in the bedroom this often
NIGHT_PERCENTILE = 99
NIGHT_FLOOR = 30               # never call fewer night-time movements than this unusual
AWAY_PERCENTILE = 99


def part_of_day(hour):
    if hour >= 22 or hour < 6:
        return "night"
    return "morning" if hour < 12 else "afternoon" if hour < 18 else "evening"


def percentile(values, q):
    ordered = sorted(values)
    if not ordered:
        return None
    position = (len(ordered) - 1) * q / 100
    low = int(position)
    high = min(low + 1, len(ordered) - 1)
    return ordered[low] + (ordered[high] - ordered[low]) * (position - low)


def counter_percentile(counter, q):
    """Percentile of values stored as {value: count}."""
    total = sum(counter.values())
    if not total:
        return None
    index, seen = round((total - 1) * q / 100), 0      # nearest rank
    for value in sorted(counter):
        seen += counter[value]
        if seen > index:
            return value
    return max(counter)


def night_of(stamp):
    """Nights are named after the evening they start on."""
    return (stamp - timedelta(hours=12)).date().isoformat()


def _day():
    return {"gaps": {}, "door_open": defaultdict(list), "away": [], "temperatures": defaultdict(Counter),
            "sensor_gap": {}, "on_seconds": defaultdict(Counter),
            "home_seconds": [0.0] * 24, "bedroom_seconds": [0.0] * 24}


class AlertLearner:
    def __init__(self, home):
        self.home = home
        self.days = {}                         # ISO date -> daily summary
        self.nights = defaultdict(Counter)     # night -> hour -> motions outside the bedroom
        self.anomalous_nights = set()
        self.excluded = Counter()              # observations not learned from, by kind
        self.opened = {}
        self.on_since = {}
        self.seen = {}
        self.last_motion = None                # (timestamp, room)
        self.left = None                       # when the resident went out
        self.previous = None                   # (time, presence, room) at the last update
        self.limits = None                     # limits in force while observing (None: learn everything)
        self.faulty = False

    def _bucket(self, stamp):
        key = stamp.date().isoformat()
        if key not in self.days:
            self.days[key] = _day()
        return self.days[key]

    def _account_time(self, now, model):
        """Add the time since the previous update to the per-hour presence totals."""
        if self.previous:
            moment, presence, room = self.previous
            while moment < now and presence == "home":
                boundary = min(now, moment.replace(minute=0, second=0, microsecond=0) + timedelta(hours=1))
                seconds = (boundary - moment).total_seconds()
                bucket = self._bucket(moment)
                bucket["home_seconds"][moment.hour] += seconds
                if room in SLEEP_ROOMS:
                    bucket["bedroom_seconds"][moment.hour] += seconds
                moment = boundary
            # Track trips out from the model's presence, not from transition messages.
            if presence != "away" and model.resident["presence"] == "away":
                self.left = model.resident["since"] or now
            elif presence == "away" and model.resident["presence"] == "home" and self.left:
                self._learn("away", (now - self.left).total_seconds(), self._bucket(now)["away"].append,
                            lambda limits, value: limits.get("away_seconds") and value > limits["away_seconds"])
                self.left = None
        self.previous = (now, model.resident["presence"], model.resident["room"])

    def _learn(self, kind, value, store, broken=None):
        """Store an observation unless it broke the limits in force when it was seen."""
        if self.faulty:
            self.excluded[f"{kind} (sensor fault)"] += 1
        elif self.limits and broken and broken(self.limits, value):
            self.excluded[kind] += 1
        else:
            store(value)

    def tick(self, model, now, limits=None):
        self.limits, self.faulty = limits, model.fault["active"]
        self._account_time(now, model)

    def observe(self, model, event, limits=None):
        """Learn from one reading, after ``model.apply(event)``."""
        self.limits, self.faulty = limits, model.fault["active"]
        stamp = datetime.fromisoformat(event["timestamp"])
        self._account_time(stamp, model)
        sensor, bucket = event["sensor_id"], self._bucket(stamp)
        if sensor in self.seen:
            gap = (stamp - self.seen[sensor]).total_seconds()
            self._learn("sensor_gap", gap,
                        lambda value: bucket["sensor_gap"].__setitem__(sensor, max(value, bucket["sensor_gap"].get(sensor, 0))),
                        lambda lim, value: value > lim.get("sensor_silent_seconds", {}).get(sensor, float("inf")))
        self.seen[sensor] = stamp
        if event["value"] is None:
            return
        kind = event["sensor_type"]
        if kind == "temperature":
            room = self.home["sensors"][sensor]["room"]

            def outside(lim, value):
                low, high = lim.get("temperature_range", {}).get(room, (None, None))
                return low is not None and not low <= value <= high
            self._learn("temperature", event["value"], lambda value: bucket["temperatures"][room].update([value]),
                        outside)
        elif kind == "door":
            if event["value"] == "OPEN":
                self.opened[sensor] = stamp
            elif sensor in self.opened:
                self._learn("door_open", (stamp - self.opened.pop(sensor)).total_seconds(),
                            bucket["door_open"][sensor].append,
                            lambda lim, value: value > lim.get("door_open_seconds", {}).get(sensor, float("inf")))
        elif event["value"] == "ON":
            self.on_since.setdefault(sensor, stamp)
            if self.last_motion and model.resident["presence"] == "home" and not self.faulty:
                before, room = self.last_motion
                key = f"{room}|{part_of_day(before.hour)}"

                def too_quiet(lim, value):
                    return value > lim.get("inactivity_seconds", {}).get(key, lim.get("inactivity_default_seconds", 1e18))
                self._learn("inactivity", (stamp - before).total_seconds(),
                            lambda value: bucket["gaps"].__setitem__(key, max(value, bucket["gaps"].get(key, 0))),
                            too_quiet)
            room = model.resident["room"]
            self.last_motion = (stamp, room) if room and not self.faulty else self.last_motion
            if room and room not in SLEEP_ROOMS and not self.faulty:
                night = night_of(stamp)
                self.nights[night][stamp.hour] += 1
                if limits and limits.get("night_motion_outside_bedroom") is not None \
                        and stamp.hour in limits.get("night_hours", ()) \
                        and sum(c for h, c in self.nights[night].items() if h in limits["night_hours"]) \
                        > limits["night_motion_outside_bedroom"]:
                    self.anomalous_nights.add(night)
        else:
            if sensor in self.on_since:
                seconds = int(round((stamp - self.on_since.pop(sensor)).total_seconds()))
                self._learn("motion_on", seconds, lambda value: bucket["on_seconds"][sensor].update([value]),
                            lambda lim, value: value > lim.get("stuck_on_seconds", {}).get(sensor, float("inf")))

    def thresholds(self, start=None, end=None, source="train split"):
        """Alert limits from the days in [start, end). Dates are ISO strings or datetimes."""
        start = start.date().isoformat() if isinstance(start, datetime) else start
        end = end.date().isoformat() if isinstance(end, datetime) else end
        days = [day for key, day in sorted(self.days.items())
                if (start is None or key >= start) and (end is None or key < end)]
        gaps, sensor_gap = {}, {}
        door_open, temperatures, on_seconds = defaultdict(list), defaultdict(Counter), defaultdict(Counter)
        away, home_seconds, bedroom_seconds = [], [0.0] * 24, [0.0] * 24
        for day in days:
            for key, value in day["gaps"].items():
                gaps[key] = max(value, gaps.get(key, 0))
            for key, value in day["sensor_gap"].items():
                sensor_gap[key] = max(value, sensor_gap.get(key, 0))
            for key, values in day["door_open"].items():
                door_open[key] += values
            for key, values in day["temperatures"].items():
                temperatures[key].update(values)
            for key, values in day["on_seconds"].items():
                on_seconds[key].update(values)
            away += day["away"]
            for hour in range(24):
                home_seconds[hour] += day["home_seconds"][hour]
                bedroom_seconds[hour] += day["bedroom_seconds"][hour]
        night_hours = [hour for hour in range(24) if home_seconds[hour]
                       and bedroom_seconds[hour] / home_seconds[hour] >= NIGHT_BED_SHARE]
        # A night is named after the evening it starts on, so each day in the window has one.
        nights = [key for key, _ in self._dated(start, end) if key not in self.anomalous_nights]
        nightly = [sum(count for hour, count in self.nights[night].items() if hour in night_hours)
                   for night in nights]
        return {
            "learned_from": source,
            "days": len(days),
            "inactivity_seconds": {key: max(INACTIVITY_FLOOR, INACTIVITY_MARGIN * longest)
                                   for key, longest in sorted(gaps.items())},
            "inactivity_default_seconds": max(INACTIVITY_FLOOR, INACTIVITY_MARGIN * max(gaps.values(), default=0)),
            "door_open_seconds": {door: max(DOOR_FLOOR, DOOR_MARGIN * percentile(values, 99))
                                  for door, values in sorted(door_open.items()) if values},
            "away_seconds": percentile(away, AWAY_PERCENTILE),
            "temperature_range": {room: [counter_percentile(values, 0.1) - TEMPERATURE_MARGIN,
                                         counter_percentile(values, 99.9) + TEMPERATURE_MARGIN]
                                  for room, values in sorted(temperatures.items()) if values},
            "sensor_silent_seconds": {sensor: max(SILENT_FLOOR, SILENT_MARGIN * gap)
                                      for sensor, gap in sorted(sensor_gap.items())},
            "stuck_on_seconds": {sensor: max(STUCK_FLOOR, STUCK_MARGIN * counter_percentile(values, 99.9))
                                 for sensor, values in sorted(on_seconds.items()) if values},
            "night_hours": night_hours,
            "night_motion_outside_bedroom": max(NIGHT_FLOOR, percentile(nightly, NIGHT_PERCENTILE)) if nightly else None,
            "nights_observed": len(nightly),
            "trips_observed": len(away),
        }

    def _dated(self, start, end):
        return [(key, day) for key, day in sorted(self.days.items())
                if (start is None or key >= start) and (end is None or key < end)]

    def compact(self):
        """Drop per-reading bookkeeping before saving; daily summaries are kept."""
        self.limits = None
        self.faulty = False
        return self


def merge_limits(base, update):
    """Take every limit from ``update`` that could be learned, the rest from ``base``."""
    merged = dict(base)
    for key, value in update.items():
        if isinstance(value, dict):
            merged[key] = {**base.get(key, {}), **value}
        elif value is not None and value != []:
            merged[key] = value
    return merged


def _duration(seconds):
    seconds = int(seconds)
    if seconds < 3600:
        return f"{seconds // 60} min"
    return f"{seconds // 3600} h {seconds % 3600 // 60:02} min"


class AlertEngine:
    def __init__(self, home, thresholds):
        self.home, self.limits = home, thresholds
        self.active = {}                    # alert id -> alert
        self.night_motion = deque()         # timestamps of motion outside the bedroom tonight
        self.night = None
        self.started = None                 # first moment seen, used for silent sensors
        self.invalid = {}                   # sensor -> (last time, raw value, count within the hold)

    def observe(self, model, event):
        """Feed every reading, valid or not, after ``model.apply(event)``."""
        stamp = datetime.fromisoformat(event["timestamp"])
        if event["value"] is None:
            last = self.invalid.get(event["sensor_id"])
            count = last[2] + 1 if last and stamp - last[0] <= INVALID_HOLD else 1
            self.invalid[event["sensor_id"]] = (stamp, event.get("raw_value"), count)
            return
        if event["sensor_type"] != "motion" or event["value"] != "ON" or model.fault["active"]:
            return
        if night_of(stamp) != self.night:
            self.night, self.night_motion = night_of(stamp), deque()
        room = model.resident["room"]
        if stamp.hour in self.limits["night_hours"] and room and room not in SLEEP_ROOMS:
            self.night_motion.append(stamp)

    def evaluate(self, model, now):
        """Return (raised, cleared) alert lists and update ``self.active``."""
        self.started = self.started or now
        limits, found = self.limits, {}

        def add(alert_id, kind, since, message, **details):
            found[alert_id] = {"id": alert_id, "type": kind, "since": since.isoformat(),
                               "message": message, **details}

        # Invalid conditions first: while the sensors are faulty, behaviour alerts are unreliable.
        fault = model.fault
        if fault["active"]:
            add("fault", "sensor_fault", fault["since"],
                f"{fault['peak']} of 31 motion sensors reported movement at the same moment. One person "
                f"cannot do this: likely a sensor network fault. Location and activity are unreliable.",
                peak=fault["peak"])
        for sensor, (stamp, raw, count) in self.invalid.items():
            if now - stamp <= INVALID_HOLD:
                add(f"invalid:{sensor}", "sensor_invalid_reading", stamp,
                    f"Sensor {sensor} sent {count} unreadable value{'s' if count > 1 else ''} "
                    f"(last: '{raw}'). Its last valid reading is kept.",
                    sensor=sensor, raw_value=raw)
        if not fault["active"]:
            for sensor in model.motion_on:
                limit = limits.get("stuck_on_seconds", {}).get(sensor)
                stamp = model.sensors[sensor]["timestamp"]
                if limit and stamp and (now - stamp).total_seconds() > limit:
                    add(f"stuck:{sensor}", "sensor_stuck_on", stamp + timedelta(seconds=limit),
                        f"Motion sensor {sensor} has reported movement for {_duration((now - stamp).total_seconds())} "
                        f"without a break. It normally switches off within seconds.",
                        sensor=sensor, limit_seconds=limit)
        for sensor, limit in limits["sensor_silent_seconds"].items():
            last = model.sensors[sensor]["last_seen"] or self.started
            if (now - last).total_seconds() > limit:
                add(f"silent:{sensor}", "sensor_silent", last + timedelta(seconds=limit),
                    f"Sensor {sensor} has sent nothing for {_duration((now - last).total_seconds())}. "
                    f"Its longest normal silence is {_duration(limit / SILENT_MARGIN)}.",
                    sensor=sensor, limit_seconds=limit)

        resident = model.resident
        if resident["presence"] == "home" and resident["last_motion"] and resident["room"] and not fault["active"]:
            key = f"{resident['room']}|{part_of_day(resident['last_motion'].hour)}"
            limit = limits["inactivity_seconds"].get(key, limits["inactivity_default_seconds"])
            silent = (now - resident["last_motion"]).total_seconds()
            if silent > limit:
                room = model.rooms[resident["room"]]["name"]
                add("inactivity", "unusual_inactivity", resident["last_motion"] + timedelta(seconds=limit),
                    f"No movement for {_duration(silent)} in the {room.lower()}. "
                    f"Normal for this room and time of day is under {_duration(limit)}.",
                    room=resident["room"], limit_seconds=limit)
        if resident["presence"] == "away" and limits["away_seconds"] and resident["since"]:
            away = (now - resident["since"]).total_seconds()
            if away > limits["away_seconds"]:
                add("away", "away_unusually_long", resident["since"] + timedelta(seconds=limits["away_seconds"]),
                    f"Out of the house for {_duration(away)}. "
                    f"99% of earlier trips were shorter than {_duration(limits['away_seconds'])}.",
                    limit_seconds=limits["away_seconds"])
        for door, state in model.doors.items():
            limit = limits["door_open_seconds"].get(door)
            if state["state"] == "OPEN" and limit and door in self.home["exit_doors"]:
                open_for = (now - state["since"]).total_seconds()
                if open_for > limit:
                    name = self.home["exit_doors"][door]["name"]
                    add(f"door:{door}", "door_open_too_long", state["since"] + timedelta(seconds=limit),
                        f"{name} open for {_duration(open_for)}. Normal is under {_duration(limit)}.",
                        sensor=door, limit_seconds=limit)
        for room, reading in model.temperatures.items():
            low, high = limits["temperature_range"].get(room, (None, None))
            if low is not None and not low <= reading["value"] <= high:
                side = "cold" if reading["value"] < low else "hot"
                add(f"temperature:{room}", f"room_too_{side}", reading["timestamp"],
                    f"{model.rooms[room]['name']} is {reading['value']:.1f} C. "
                    f"Normal range is {low:.1f} to {high:.1f} C.",
                    room=room, celsius=reading["value"], normal_range=[low, high])
        limit = limits["night_motion_outside_bedroom"]
        if limit is not None and self.night == night_of(now) and len(self.night_motion) > limit \
                and (now.hour in limits["night_hours"]):
            add("night", "night_wandering", self.night_motion[int(limit)],
                f"{len(self.night_motion)} movements outside the bedroom tonight. "
                f"{NIGHT_PERCENTILE}% of nights have at most {limit:.0f}.",
                count=len(self.night_motion), limit=limit)

        raised = [alert for alert_id, alert in found.items() if alert_id not in self.active]
        cleared = [alert for alert_id, alert in self.active.items() if alert_id not in found]
        # Keep the original start time and refresh the text of alerts that continue.
        for alert_id, alert in found.items():
            if alert_id in self.active:
                alert["since"] = self.active[alert_id]["since"]
        self.active = found
        return raised, cleared

    def current(self):
        return sorted(self.active.values(), key=lambda alert: alert["since"])
