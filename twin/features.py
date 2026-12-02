"""Features for activity recognition, computed the same way in training and live.

A feature vector is produced at every motion ``ON`` reading. It only uses
readings at or before that moment, plus the home model's current view of the
resident (room and time in that room).
"""

from collections import deque
from datetime import timedelta
import math

WINDOW = timedelta(minutes=5)
GAP_CAP = 6 * 3600.0      # seconds; longer silences all look the same to the model

# Annotated activity -> class predicted by the model. Activities not listed are
# not predicted: Respirate and Housekeeping are too rare, and Enter_Home and
# Leave_Home are handled by the home model's presence logic.
ACTIVITY_CLASS = {
    "Sleeping": "Sleep",
    "Bed_to_Toilet": "Toilet",
    "Meal_Preparation": "Kitchen",
    "Wash_Dishes": "Kitchen",
    "Eating": "Eating",
    "Relax": "Leisure",
    "Work": "Work",
}
CLASSES = ["Sleep", "Toilet", "Kitchen", "Eating", "Leisure", "Work"]


class FeatureTracker:
    def __init__(self, home):
        layout = home["sensors"]
        self.motion = sorted(s for s, info in layout.items() if info["sensor_type"] == "motion")
        self.doors = sorted(s for s, info in layout.items() if info["sensor_type"] == "door")
        self.rooms = list(home["rooms"])
        self.motion_index = {sensor: i for i, sensor in enumerate(self.motion)}
        self.door_index = {sensor: i for i, sensor in enumerate(self.doors)}
        self.room_index = {room: i for i, room in enumerate(self.rooms)}
        self.sensor_room = {s: self.room_index[layout[s]["room"]] for s in self.motion}
        self.names = (
            ["hour_sin", "hour_cos"]
            + [f"count5m_{s}" for s in self.motion]
            + [f"last_sensor_{s}" for s in self.motion]
            + [f"resident_in_{r}" for r in self.rooms]
            + ["log_seconds_in_room", "log_gap_since_previous_motion"]
            + [f"log_since_motion_{r}" for r in self.rooms]
            + [f"door_events5m_{d}" for d in self.doors]
            + [f"door_open_{d}" for d in self.doors]
            + ["motion_events5m", "rooms_with_motion5m"]
        )
        self.recent_motion = deque()          # (timestamp, motion index)
        self.recent_doors = deque()           # (timestamp, door index)
        self.counts = [0] * len(self.motion)
        self.door_counts = [0] * len(self.doors)
        self.door_open = [0] * len(self.doors)
        self.room_last_motion = [None] * len(self.rooms)
        self.previous_motion = None

    def _expire(self, now):
        limit = now - WINDOW
        while self.recent_motion and self.recent_motion[0][0] < limit:
            self.counts[self.recent_motion.popleft()[1]] -= 1
        while self.recent_doors and self.recent_doors[0][0] < limit:
            self.door_counts[self.recent_doors.popleft()[1]] -= 1

    def update(self, sensor, value, stamp, resident_room=None, resident_since=None):
        """Feed one valid reading. Returns a feature vector for a motion ``ON``, else None."""
        if sensor in self.door_index:
            index = self.door_index[sensor]
            self.recent_doors.append((stamp, index))
            self.door_counts[index] += 1
            self.door_open[index] = 1 if value == "OPEN" else 0
            return None
        if sensor not in self.motion_index or value != "ON":
            return None
        self._expire(stamp)
        index = self.motion_index[sensor]
        gap = (stamp - self.previous_motion).total_seconds() if self.previous_motion else GAP_CAP
        self.recent_motion.append((stamp, index))
        self.counts[index] += 1
        self.room_last_motion[self.sensor_room[sensor]] = stamp
        self.previous_motion = stamp

        hour = (stamp.hour + stamp.minute / 60 + stamp.second / 3600) / 24 * 2 * math.pi
        last_sensor = [0] * len(self.motion)
        last_sensor[index] = 1
        in_room = [0] * len(self.rooms)
        seconds_in_room = 0.0
        if resident_room is not None:
            in_room[self.room_index[resident_room]] = 1
            if resident_since is not None:
                seconds_in_room = max(0.0, (stamp - resident_since).total_seconds())
        since = [math.log1p(min(GAP_CAP, (stamp - last).total_seconds())) if last else math.log1p(GAP_CAP)
                 for last in self.room_last_motion]
        active_rooms = len({self.sensor_room[self.motion[i]] for i, c in enumerate(self.counts) if c})
        return ([math.sin(hour), math.cos(hour)] + self.counts + last_sensor + in_room
                + [math.log1p(min(GAP_CAP, seconds_in_room)), math.log1p(min(GAP_CAP, gap))]
                + since + self.door_counts + self.door_open
                + [len(self.recent_motion), active_rooms])


def smooth(previous, new, seconds_since_previous, tau):
    """Blend a new prediction with the running one.

    Readings that follow each other within seconds share most of their evidence,
    so a single odd one should not flip the activity. The longer the pause since
    the previous reading, the more the new prediction counts. ``tau`` is the pause
    (in seconds) after which the old estimate has lost about two thirds of its weight.
    """
    if previous is None or not tau:
        return list(new)
    weight = 1.0 - math.exp(-max(0.0, seconds_since_previous) / tau)
    weight = max(weight, 0.2)
    return [weight * fresh + (1.0 - weight) * old for old, fresh in zip(previous, new)]


def smooth_sequence(stamps, probabilities, tau):
    """Smooth a whole run of predictions in time order (used for training and evaluation)."""
    result, previous, last = [], None, None
    for stamp, row in zip(stamps, probabilities):
        previous = smooth(previous, row, (stamp - last).total_seconds() if last else 0.0, tau)
        last = stamp
        result.append(previous)
    return result
