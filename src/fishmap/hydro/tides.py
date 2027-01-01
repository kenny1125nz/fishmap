"""Official LINZ tide tables -> smooth tide-height time series.

Parses the daily high/low CSV tables published by LINZ for Wellington and
interpolates smoothly between consecutive high/low waters with a cosine curve.
Times in the CSV are local New Zealand clock time (NZST/NZDT); simulation
datetimes passed in may be timezone-aware and are converted to local time.
"""

from __future__ import annotations

import bisect
import math
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from zoneinfo import ZoneInfo


@dataclass(frozen=True)
class TideEvent:
    time: datetime  # local naive clock time
    height_m: float


class TideSeries:
    def __init__(
        self,
        events: list[TideEvent],
        datum_m: float,
        timezone: str = "Pacific/Auckland",
    ):
        self.events = sorted(events, key=lambda event: event.time)
        if len(self.events) < 2:
            raise ValueError("At least two tide events are required")
        self.datum_m = float(datum_m)
        self.timezone = ZoneInfo(timezone)
        self._times = [event.time for event in self.events]

    @classmethod
    def from_linz_csv(
        cls,
        paths: list[Path | str],
        datum_m: float,
        timezone: str = "Pacific/Auckland",
    ) -> "TideSeries":
        events: list[TideEvent] = []
        for path in paths:
            for line in Path(path).read_text(encoding="utf-8-sig").splitlines():
                parts = [part.strip() for part in line.strip().split(",")]
                if len(parts) < 8 or not parts[0].isdigit():
                    continue
                # Daily row: day-of-month, weekday, month, year, then time,height pairs.
                day, month, year = int(parts[0]), int(parts[2]), int(parts[3])
                rest = parts[4:]
                for index in range(0, len(rest) - 1, 2):
                    time_text, height_text = rest[index], rest[index + 1]
                    if not time_text or not height_text:
                        continue
                    hour, minute = map(int, time_text.split(":"))
                    events.append(
                        TideEvent(
                            datetime(year, month, day, hour, minute),
                            float(height_text),
                        )
                    )
        return cls(events, datum_m, timezone)

    def _local_naive(self, t: datetime) -> datetime:
        if t.tzinfo is None:
            return t
        return t.astimezone(self.timezone).replace(tzinfo=None)

    def height_m(self, t: datetime) -> float:
        """Tide height in metres above chart datum, interpolated between extrema."""
        local = self._local_naive(t)
        idx = bisect.bisect_right(self._times, local) - 1
        idx = max(0, min(idx, len(self.events) - 2))
        e0 = self.events[idx]
        e1 = self.events[idx + 1]
        span = (e1.time - e0.time).total_seconds()
        fraction = (local - e0.time).total_seconds() / span if span else 0.0
        fraction = min(1.0, max(0.0, fraction))
        # Cosine segment: zero slope at high/low waters.
        return 0.5 * (e0.height_m + e1.height_m) + 0.5 * (
            e0.height_m - e1.height_m
        ) * math.cos(math.pi * fraction)

    def anomaly_m(self, t: datetime) -> float:
        """Tide height relative to mean sea level (metres); used for model forcing."""
        return self.height_m(t) - self.datum_m
