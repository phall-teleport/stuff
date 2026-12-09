#!/usr/bin/env python3
"""Check-schedule helper for the self-rescheduling workflow.

GitHub's `schedule:` trigger never fires for this repo, so the workflow
re-dispatches itself instead. This decides when it should next run.

  slots.py due     -> prints "true" if now is within GRACE of a slot
  slots.py sleep   -> prints seconds to sleep before re-dispatching (capped
                      so the sleeping job fits GitHub's 6h job limit; a run
                      that wakes between slots just reschedules again)

Schedule (America/Los_Angeles, DST-aware): hourly 08:00-17:00, plus 23:00
and 05:00 — i.e. every hour in business hours, ~6-hourly outside them.
"""

from __future__ import annotations

import sys
from datetime import datetime, timedelta, timezone
from zoneinfo import ZoneInfo

TZ = ZoneInfo("America/Los_Angeles")
SLOT_HOURS = sorted({*range(8, 18), 23, 5})
GRACE = timedelta(minutes=20)     # dispatch latency allowance
MAX_SLEEP = timedelta(hours=5, minutes=40)  # under the 360-min job limit
WAKE_LAG = timedelta(seconds=30)  # land just after the slot, not before


def _slots_around(now: datetime):
    """Slot datetimes from yesterday through tomorrow, in order."""
    for day in (-1, 0, 1):
        d = (now + timedelta(days=day)).date()
        for h in SLOT_HOURS:
            yield datetime(d.year, d.month, d.day, h, tzinfo=TZ)


# Same-tzinfo datetimes subtract by *wall clock* in Python, which is off by an
# hour across a DST change. All arithmetic below is done in UTC.
def _utc(dt: datetime) -> datetime:
    return dt.astimezone(timezone.utc)


def is_due(now: datetime) -> bool:
    n = _utc(now)
    return any(_utc(s) <= n < _utc(s) + GRACE for s in _slots_around(now))


def sleep_seconds(now: datetime) -> int:
    # Strictly in the future: the slot this run just handled is <= now, so a
    # quick run never re-dispatches into it.
    n = _utc(now)
    nxt = next(_utc(s) for s in _slots_around(now) if _utc(s) > n)
    return int(min(nxt - n + WAKE_LAG, MAX_SLEEP).total_seconds())


def main() -> int:
    now = datetime.now(TZ)
    cmd = sys.argv[1] if len(sys.argv) > 1 else ""
    if cmd == "due":
        print("true" if is_due(now) else "false")
    elif cmd == "sleep":
        print(sleep_seconds(now))
    else:
        print(__doc__, file=sys.stderr)
        return 2
    return 0


if __name__ == "__main__":
    sys.exit(main())
