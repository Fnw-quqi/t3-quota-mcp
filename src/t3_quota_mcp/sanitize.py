"""Only fixed labels, bounded numbers and UTC timestamps leave an adapter."""

import math
import re
from datetime import UTC, datetime

_SECRET = re.compile(
    r"(?<![A-Za-z0-9])(?:bearer|ya29\.|sk-|gh[pousr]_)"
    r"|(?<![A-Za-z0-9_-])eyJ[A-Za-z0-9_-]{8,}"
    r"|[^\s@\"]+@[^\s@\"]+",
    re.IGNORECASE,
)
_PLAN = re.compile(r"[\w .()-]{1,64}")


def scrub(text: str) -> str:
    """Withhold the entire field on a match, including any token suffix."""
    return "[redacted]" if _SECRET.search(text) else text


def plan_label(value: object) -> str | None:
    """Accept only short, printable, non-secret subscription plan labels."""
    if not isinstance(value, str):
        return None
    text = value.strip()
    if not text or not _PLAN.fullmatch(text) or scrub(text) != text:
        return None
    return text


HINTS = {
    "cli_missing": "Install the CLI or set its executable in binaries.",
    "cli_unavailable": "Check the executable path and permissions in binaries.",
    "cli_failed": "Check the CLI login for this account and its network access.",
    "profile_missing": "Check profileDir and authorize that isolated profile first.",
    "timeout": "Check network and proxy settings or increase perAccountTimeoutSec.",
    "output_too_large": "Check the CLI version and disable verbose output.",
    "invalid_output": "Check that the CLI supports JSON usage output.",
    "quota_unavailable": "Check this account's login, subscription and CLI version.",
    "refresh_cooldown": "Wait for the refresh interval before trying again.",
    "internal_error": "Check the local installation and rerun t3-quota-mcp doctor.",
}


class CollectError(Exception):
    """Only known codes can reach the client."""

    def __init__(self, code: str):
        self.code = code if code in HINTS else "internal_error"
        super().__init__(self.code)


def iso(dt: datetime) -> str:
    return dt.astimezone(UTC).isoformat(timespec="seconds").replace("+00:00", "Z")


def now_iso() -> str:
    return iso(datetime.now(UTC))


def reset_at(value: object) -> str | None:
    if isinstance(value, str) and len(value) <= 45:
        try:
            dt = datetime.fromisoformat(value)
            if dt.tzinfo:
                return iso(dt)
        except (ValueError, OverflowError):
            pass
    return None


def number(value: object, high: float = math.inf) -> float | None:
    if type(value) in (int, float) and 0 <= value <= high:
        try:
            if math.isfinite(value):
                return float(value)
        except OverflowError:
            pass
    return None


def window(label: str, pool: str, left: float, resets: object) -> dict:
    """Labels and pools are generated locally, never copied from a CLI."""
    percent = round(max(0.0, min(100.0, left)), 4)
    return {
        "label": scrub(label),
        "pool": scrub(pool),
        "leftPercent": int(percent) if percent.is_integer() else percent,
        "resetsAt": reset_at(resets),
    }
