"""Market sessions, for deciding what needs refreshing (holidays are not modeled: a holiday just
looks like a quiet trading day, which costs one extra refresh at most)."""
from datetime import datetime, time as dtime, timedelta, timezone
from zoneinfo import ZoneInfo

SESS = {"kr": (ZoneInfo("Asia/Seoul"), dtime(9, 0), dtime(15, 30)),
        "us": (ZoneInfo("America/New_York"), dtime(9, 30), dtime(16, 0))}


def is_open(mk, now=None):
    tz, o, c = SESS[mk]
    t = (now or datetime.now(timezone.utc)).astimezone(tz)
    return t.weekday() < 5 and o <= t.time() < c


def last_close(mk, now=None):
    """UTC datetime of the most recent session close at or before now."""
    tz, _, c = SESS[mk]
    t = (now or datetime.now(timezone.utc)).astimezone(tz)
    d = t.date()
    for _ in range(8):
        cl = datetime.combine(d, c, tz)
        if d.weekday() < 5 and cl <= t:
            return cl.astimezone(timezone.utc)
        d -= timedelta(days=1)
    return None


def needs_refresh(mk, built_iso, settle_min=20, now=None):
    """Live data: refresh every run while the market trades, then once more after the close has settled."""
    now = now or datetime.now(timezone.utc)
    if not built_iso:
        return True
    try:
        built = datetime.fromisoformat(built_iso)
    except ValueError:
        return True
    if is_open(mk, now):
        return True
    lc = last_close(mk, now)
    return bool(lc) and built < lc + timedelta(minutes=settle_min) <= now
