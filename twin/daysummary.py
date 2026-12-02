"""How the resident spent the last 24 hours of dataset time.

The ML layer reports the current activity (or "Away") after every reading and
clock tick. This keeps those reports as time segments and sums them over a
rolling 24-hour window.
"""

from collections import deque
from datetime import timedelta

WINDOW = timedelta(hours=24)


class DaySummary:
    def __init__(self, window=WINDOW):
        self.window = window
        self.segments = deque()       # closed segments: (start, end, label)
        self.current = None           # (label, start) of the open segment
        self.first = None             # earliest moment observed

    def update(self, now, label):
        """Record that ``label`` holds at ``now``. A None label is not counted."""
        if self.first is None:
            self.first = now
        if self.current and now < self.current[1]:
            return
        if not self.current or self.current[0] != label:
            if self.current and self.current[0] is not None:
                self.segments.append((self.current[1], now, self.current[0]))
            self.current = (label, now)
        while self.segments and self.segments[0][1] <= now - self.window:
            self.segments.popleft()

    def summary(self, now):
        if self.first is None:
            return None
        start = max(self.first, now - self.window)
        totals = {}
        pieces = list(self.segments)
        if self.current and self.current[0] is not None:
            pieces.append((self.current[1], now, self.current[0]))
        for left, right, label in pieces:
            seconds = (min(right, now) - max(left, start)).total_seconds()
            if seconds > 0:
                totals[label] = totals.get(label, 0.0) + seconds
        return {
            "window_hours": self.window.total_seconds() / 3600,
            "covered_hours": round((now - start).total_seconds() / 3600, 3),
            "hours": {label: round(seconds / 3600, 3)
                      for label, seconds in sorted(totals.items(), key=lambda item: -item[1])},
        }
