"""Yemen local-time helpers backed by the bundled IANA timezone database."""
from datetime import datetime
from zoneinfo import ZoneInfo

YEMEN_ZONE_KEY = "Asia/Aden"
YEMEN_TZ = ZoneInfo(YEMEN_ZONE_KEY)


def yemen_tzinfo():
    """Return the named Yemen timezone; never infer it from the host OS setting."""
    return YEMEN_TZ


def yemen_now():
    """Return the current instant in Yemen local time."""
    return datetime.now(YEMEN_TZ)


def to_yemen(value):
    """Convert an aware datetime to Yemen time; treat naive values as Yemen wall time."""
    if value is None:
        return None
    if value.tzinfo is None:
        value = value.replace(tzinfo=YEMEN_TZ)
    return value.astimezone(YEMEN_TZ)


# Compatibility aliases for any existing callers of the earlier helper names.
def local_tzinfo():
    return yemen_tzinfo()


def local_now():
    return yemen_now()


def to_local(value):
    return to_yemen(value)
