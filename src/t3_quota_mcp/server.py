"""One read-only MCP tool and a per-account snapshot cache."""

import asyncio
import copy
import json
import time
from typing import Any

from mcp.server.fastmcp import FastMCP
from mcp.server.fastmcp.exceptions import ToolError
from mcp.types import ToolAnnotations

from .adapters import agy, codexbar
from .adapters.base import QuotaSnapshot
from .config import Account, AccountState, Config, ConfigError, safe_id
from .sanitize import CollectError, now_iso, plan_label, scrub


async def collect(config: Config, account: Account, force: bool = False) -> dict:
    state = config.states.setdefault(account.id, AccountState())

    def base_row(detected: str | None = None) -> dict:
        row = {"providerInstanceId": account.id, "displayName": account.label, "adapter": account.adapter}
        plan = detected or state.plan or account.plan
        if plan:
            row["plan"] = plan
        return row

    def fallback() -> dict:
        return {
            **base_row(), "status": "stale" if state.usage else "unknown",
            "cached": state.usage is not None, "usage": copy.deepcopy(state.usage),
            "error": state.error or "refresh_cooldown",
        }

    async with state.lock:
        now = time.monotonic()
        cooling = state.last_attempt is not None and now - state.last_attempt < config.cooldown
        if state.usage and not state.error and now - state.checked < config.ttl and (not force or cooling):
            return {**base_row(), "status": "ok", "cached": True, "usage": copy.deepcopy(state.usage)}
        if cooling:
            return fallback()

        adapter = agy if account.adapter == "agy" else codexbar
        try:
            raw_result = await adapter.collect(account, config.binaries[account.adapter], config.timeout)
            if isinstance(raw_result, QuotaSnapshot):
                windows = raw_result.windows
                detected_plan = plan_label(raw_result.plan)
            else:
                windows = raw_result
                detected_plan = None
            if not windows:
                raise CollectError("quota_unavailable")
        except CollectError as exc:
            state.error = exc.code
        except Exception:
            # Keep a broken adapter from cancelling other accounts or leaking CLI data.
            state.error = "internal_error"
        else:
            state.error = None
            state.checked = time.monotonic()
            state.plan = detected_plan
            state.usage = {"checkedAt": now_iso(), "windows": windows}

        # Start cooldown at completion so queued callers share even slow failures.
        state.last_attempt = time.monotonic()
        if state.error:
            return fallback()
        return {**base_row(state.plan), "status": "ok", "cached": False, "usage": copy.deepcopy(state.usage)}


async def get_account_quotas(
    config: Config, instance_ids: list[str] | None = None, force_refresh: bool = False,
) -> dict[str, Any]:
    selected = config.accounts
    if not isinstance(force_refresh, bool):
        raise ConfigError("Use a boolean refresh flag.")
    if instance_ids is not None:
        by_id = {account.id: account for account in config.accounts}
        if not isinstance(instance_ids, list) or any(
            not safe_id(key) or key not in by_id for key in instance_ids
        ):
            raise ConfigError("Use configured instance IDs only.")
        selected = tuple(by_id[key] for key in dict.fromkeys(instance_ids))
    rows = await asyncio.gather(*(collect(config, account, force_refresh) for account in selected))
    result = {
        "schemaVersion": "1.0", "generatedAt": now_iso(),
        "cacheTtlSec": config.ttl, "accounts": rows,
    }
    # Fail closed if any future field bypasses the adapters' output allowlist.
    serialized = json.dumps(result, allow_nan=False)
    if scrub(serialized) != serialized:
        raise CollectError("invalid_output")
    return result


class _QuotaServer(FastMCP):
    async def call_tool(self, name: str, arguments: dict[str, Any]):
        # SDK validation happens before the tool body and can echo the raw input.
        try:
            ids = arguments.get("instance_ids")
            if (
                name != "get_account_quotas"
                or arguments.keys() - {"instance_ids", "force_refresh"}
                or not isinstance(arguments.get("force_refresh", False), bool)
                or (ids is not None and not isinstance(ids, list))
            ):
                raise ValueError
            return await super().call_tool(name, arguments)
        except Exception:
            raise ToolError("The quota query failed.") from None


def create_server(config: Config) -> FastMCP:
    app = _QuotaServer("t3-quota-mcp", log_level="WARNING")

    @app.tool(
        name="get_account_quotas",
        annotations=ToolAnnotations(
            title="Get subscription quotas",
            readOnlyHint=True,
            destructiveHint=False,
            idempotentHint=True,
            openWorldHint=True,
        )
    )
    async def query(
        instance_ids: list[str] | None = None, force_refresh: bool = False,
    ) -> dict[str, Any]:
        """Read remaining quotas and reset times for configured T3 provider instance IDs.

        Omit instance_ids for all accounts. Force refresh still respects the cooldown.
        """
        return await get_account_quotas(config, instance_ids, force_refresh)

    return app
