"""Shared numerical and Eastern-calendar helpers for NBA modules."""
from datetime import datetime
import math
from zoneinfo import ZoneInfo

EASTERN = ZoneInfo('America/New_York')


def finite_number(value):
    try:
        result = float(value)
        return result if math.isfinite(result) else None
    except (ValueError, TypeError):
        return None


def game_day(value):
    try:
        stamp = datetime.fromisoformat(str(value).replace('Z', '+00:00'))
        return (stamp.astimezone(EASTERN).date() if stamp.tzinfo else stamp.date()).isoformat()
    except (ValueError, TypeError):
        return None
