"""Normalize usage for an independently authorized AGY profile."""

import re

from ..config import Account
from ..sanitize import CollectError, number, window
from .base import read_json

ARGS = ("--no-server", "usage", "--json")
_ORDER = {"5-hour": 0, "Weekly": 1}


def _pool(group: dict, index: int) -> str:
    for key in ("name", "label", "group_title", "model_group", "group", "id"):
        value = group.get(key)
        if isinstance(value, str) and (text := value.strip().lower()):
            if "gemini" in text:
                return "gemini"
            if any(word in text for word in ("claude", "gpt", "third-party", "3p")):
                return "claude-gpt"
    return f"group-{index}"


def _label(bucket: dict, index: int) -> str:
    for key in ("window", "name"):
        value = bucket.get(key)
        if not isinstance(value, str):
            continue
        text = re.sub(r"[-_\s]+", " ", value.lower())
        if re.search(r"\b(?:5h|(?:5|five) hours?)\b", text):
            return "5-hour"
        if re.search(r"\b(?:week(?:ly)?|7d|7 days?)\b", text):
            return "Weekly"
    return f"Window {index}"


def parse_agy(data: object) -> list[dict]:
    command = data.get("command") if isinstance(data, dict) else None
    payload = command.get("data") if isinstance(command, dict) else None
    groups = payload.get("groups") if isinstance(payload, dict) else None
    if not isinstance(groups, list):
        return []
    windows = []
    for index, group in enumerate(groups[:24], 1):
        if not isinstance(group, dict) or not isinstance(group.get("buckets"), list):
            continue
        pool = _pool(group, index)
        current = []
        for n, bucket in enumerate(group["buckets"][:24], 1):
            if not isinstance(bucket, dict):
                continue
            fraction = number(bucket.get("remaining_fraction"), 1)
            if fraction is not None:
                current.append(window(_label(bucket, n), pool, fraction * 100, bucket.get("reset_time")))
        current.sort(key=lambda row: _ORDER.get(row["label"], 2))
        windows.extend(current)
    return windows


async def collect(account: Account, binary: str, timeout: float) -> list[dict]:
    if account.profile is None or not account.profile.is_dir():
        raise CollectError("profile_missing")
    return parse_agy(await read_json(account, binary, ARGS, timeout))
