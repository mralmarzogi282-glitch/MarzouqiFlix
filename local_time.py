"""Resolve the application timezone with Windows-compatible IANA support."""
import os
from datetime import datetime
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError


def local_tzinfo():
    configured = os.environ.get("MARZOUQIFLIX_TIMEZONE", "").strip()
    if configured:
        try:
            return ZoneInfo(configured)
        except ZoneInfoNotFoundError:
            pass
    return datetime.now().astimezone().tzinfo


def local_now():
    return datetime.now(local_tzinfo())


def to_local(value):
    if value is None:
        return None
    if value.tzinfo is None:
        value = value.replace(tzinfo=local_tzinfo())
    return value.astimezone()
