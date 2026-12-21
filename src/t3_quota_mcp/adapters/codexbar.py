"""Normalize CodexBar's single-provider Codex response."""

from ..config import Account
from ..sanitize import number, plan_label, window
from .base import QuotaSnapshot, read_json

ARGS = ("usage", "--provider", "codex", "--format", "json")


def parse_codex(data: object) -> list[dict]:
    if not isinstance(data, list) or len(data) != 1 or not isinstance(data[0], dict):
        return []
    item = data[0]
    if item.get("provider", "codex") != "codex":
        return []
    windows = []
    usage = item.get("usage")
    if isinstance(usage, dict):
        for key in ("primary", "secondary", "tertiary"):
            row = usage.get(key)
            if not isinstance(row, dict):
                continue
            used = number(row.get("usedPercent"), 100)
            if used is not None:
                minutes = number(row.get("windowMinutes"))
                label = {300: "5-hour", 10080: "Weekly"}.get(minutes, key.title())
                windows.append(window(label, "default", 100 - used, row.get("resetsAt")))

    credits = item.get("credits")
    monthly = credits.get("codexCreditLimit") if isinstance(credits, dict) else None
    if isinstance(monthly, dict):
        left = number(monthly.get("remainingPercent"), 100)
        if left is None:
            remaining = number(monthly.get("remaining"))
            limit = number(monthly.get("limit"))
            if limit and remaining is not None and remaining <= limit:
                left = (remaining / limit) * 100
        if left is not None:
            windows.append(window("Monthly credits", "credits", left, monthly.get("resetsAt")))
    return windows


def parse_codex_plan(data: object) -> str | None:
    if not isinstance(data, list) or len(data) != 1 or not isinstance(data[0], dict):
        return None
    item = data[0]
    if item.get("provider", "codex") != "codex":
        return None
    usage = item.get("usage")
    if not isinstance(usage, dict):
        return None
    observation = usage.get("planObservation")
    raw = observation.get("rawPlan") if isinstance(observation, dict) else None
    if raw is None:
        raw = usage.get("plan")
    return plan_label(raw)


async def collect(account: Account, binary: str, timeout: float) -> QuotaSnapshot:
    data = await read_json(account, binary, ARGS, timeout)
    return QuotaSnapshot(windows=parse_codex(data), plan=parse_codex_plan(data))
