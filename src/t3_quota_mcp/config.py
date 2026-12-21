"""Load a bounded local account map without echoing user input."""

import asyncio
import json
import os
import re
from dataclasses import dataclass, field
from pathlib import Path

from .sanitize import plan_label, scrub

DEFAULT_CONFIG = "~/.config/t3-quota-mcp/accounts.json"
CONFIG_CAP = 128 * 1024
_ID = re.compile(r"[A-Za-z0-9_-]{1,64}")
_LABEL = re.compile(r"[\w .()-]{1,64}")
_SETTINGS = {
    "cacheTtlSec": (60, 86400),
    "minRefreshIntervalSec": (10, 86400),
    "perAccountTimeoutSec": (10, 120),
}


class ConfigError(ValueError):
    """A fixed diagnostic without config values or paths."""


class ConfigMissing(ConfigError):
    """The selected config file is missing."""


@dataclass(frozen=True)
class Account:
    id: str
    label: str
    adapter: str
    profile: Path | None = field(default=None, repr=False)
    plan: str | None = None


@dataclass
class AccountState:
    """Ephemeral data scoped to one configuration and account."""

    lock: asyncio.Lock = field(default_factory=asyncio.Lock)
    usage: dict | None = None
    plan: str | None = None
    checked: float = 0
    last_attempt: float | None = None
    error: str | None = None


@dataclass(frozen=True)
class Config:
    accounts: tuple[Account, ...]
    binaries: dict[str, str] = field(repr=False)
    ttl: int = 60
    cooldown: int = 10
    timeout: int = 10
    states: dict[str, AccountState] = field(default_factory=dict, init=False, repr=False)


def safe_id(value: object) -> bool:
    return isinstance(value, str) and bool(_ID.fullmatch(value)) and scrub(value) == value


def _unique_keys(pairs: list) -> dict:
    result = dict(pairs)
    if len(result) != len(pairs):
        raise ConfigError("Duplicate config field.")
    return result


def _path(value: object) -> Path:
    if (not isinstance(value, str) or not value.strip() or len(value) > 4096
            or any(c in value for c in "\0\r\n")):
        raise ConfigError("Invalid path.")
    return Path(value).expanduser()


def _contains(parent: Path, child: Path) -> bool:
    if child.is_relative_to(parent):
        return True
    # Case-insensitive filesystems can expose the same directory under two spellings.
    if parent.exists():
        for entry in (child, *child.parents):
            if entry.exists() and parent.samefile(entry):
                return True
    return False


def _profile(value: object, profiles: set[Path]) -> Path:
    path = _path(value)
    if not path.is_absolute():
        raise ConfigError("Use absolute AGY profile directories.")
    path = path.resolve()
    home = Path.home().resolve()
    if path == Path(path.anchor) or _contains(path, home):
        raise ConfigError("Use an isolated AGY profile directory.")
    for other in profiles:
        if _contains(other, path) or _contains(path, other):
            raise ConfigError("AGY profile directories must not overlap.")
    profiles.add(path)
    return path


def _accounts(rows: object) -> tuple[Account, ...]:
    if not isinstance(rows, list) or not 1 <= len(rows) <= 24:
        raise ConfigError("Configure between 1 and 24 accounts.")
    result = []
    ids = set()
    profiles = set()
    have_codex = False
    allowed = {"id", "providerInstanceId", "displayName", "adapter", "provider", "profileDir", "plan"}
    for row in rows:
        if not isinstance(row, dict) or row.keys() - allowed:
            raise ConfigError("Invalid account fields.")
        ident = row.get("providerInstanceId", row.get("id"))
        if not safe_id(ident) or row.get("id", ident) != ident or ident in ids:
            raise ConfigError("Use a unique non-secret ID per account.")
        ids.add(ident)
        label = row.get("displayName", ident)
        if (not isinstance(label, str) or not _LABEL.fullmatch(label)
                or not label.strip() or scrub(label) != label):
            raise ConfigError("Use a short non-secret account alias.")
        raw_plan = row.get("plan")
        plan = None
        if raw_plan is not None:
            plan = plan_label(raw_plan)
            if plan is None:
                raise ConfigError("Use a short non-secret plan label.")
        adapter = row.get("adapter")
        profile = None
        if adapter == "codexbar":
            if have_codex or row.get("provider", "codex") != "codex" or "profileDir" in row:
                raise ConfigError("Only one default CodexBar Codex account is supported.")
            have_codex = True
        elif adapter == "agy" and "provider" not in row:
            profile = _profile(row.get("profileDir"), profiles)
        else:
            raise ConfigError("Invalid account adapter or provider.")
        result.append(Account(ident, label, adapter, profile, plan))
    return tuple(result)


def _validate(data: object) -> Config:
    allowed = {"schemaVersion", "accounts", "binaries", *_SETTINGS}
    if not isinstance(data, dict) or data.keys() - allowed:
        raise ConfigError("Unexpected config fields.")
    version = data.get("schemaVersion", "1.0")
    if not (version in ("1.0", "1") or (type(version) is int and version == 1)):
        raise ConfigError("Unsupported config schema version.")
    binaries = {"codexbar": "codexbar", "agy": "agy"}
    overrides = data.get("binaries", {})
    if not isinstance(overrides, dict) or overrides.keys() - binaries.keys():
        raise ConfigError("Invalid binaries mapping.")
    for key, value in overrides.items():
        path = _path(value)
        if value.startswith("-"):
            raise ConfigError("Invalid executable name.")
        binaries[key] = str(path) if value.startswith("~") else value
    settings = []
    for key, (default, high) in _SETTINGS.items():
        value = data.get(key, default)
        if type(value) is not int or not 1 <= value <= high:
            raise ConfigError(f"Invalid {key}.")
        settings.append(value)
    ttl, cooldown, timeout = settings
    if cooldown > ttl:
        raise ConfigError("minRefreshIntervalSec cannot exceed cacheTtlSec.")
    return Config(_accounts(data.get("accounts")), binaries, ttl, cooldown, timeout)


def load_config(path: str | Path | None = None) -> Config:
    if path is None:
        path = os.environ.get("T3_QUOTA_MCP_CONFIG") or DEFAULT_CONFIG
    try:
        with Path(path).expanduser().open("rb") as file:
            raw = file.read(CONFIG_CAP + 1)
        if len(raw) > CONFIG_CAP:
            raise ConfigError("Config exceeds size limit.")
        return _validate(json.loads(raw, object_pairs_hook=_unique_keys))
    except ConfigError:
        raise
    except FileNotFoundError:
        raise ConfigMissing("Config file not found.") from None
    except (OSError, TypeError, ValueError, RuntimeError, OverflowError):
        raise ConfigError("Could not open or parse config.") from None
