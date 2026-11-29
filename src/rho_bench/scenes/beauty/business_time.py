"""Compare timestamps in the scenario's Asia/Shanghai business clock."""

from datetime import datetime
from zoneinfo import ZoneInfo


def local_stamp(value):
    parsed = datetime.fromisoformat(value)
    if parsed.tzinfo is not None:
        parsed = parsed.astimezone(ZoneInfo("Asia/Shanghai")).replace(tzinfo=None)
    return parsed
