"""Run the stdio server or local, sanitized diagnostics."""

import argparse
import asyncio
import os
import re
import sys

from . import __version__
from .adapters import base
from .config import Account, Config, ConfigError, ConfigMissing, load_config
from .sanitize import HINTS, CollectError, scrub
from .server import create_server, get_account_quotas

_INSTALL = {
    "codexbar": "https://github.com/steipete/CodexBar",
    "agy": "https://antigravity.google/docs/cli/reference/",
}
_VERSION = re.compile(
    r"^\s*(?:(?:codexbar|agy|antigravity)(?: cli)?\s+)?(?:version[: ]+\s*)?"
    r"v?([0-9]{1,5}\.[0-9]{1,5}\.[0-9]{1,5})(?![0-9.])",
    re.IGNORECASE,
)


async def _check_binary(account: Account, config: Config) -> tuple[bool, str]:
    adapter = account.adapter
    try:
        executable = base.resolve_binary(config.binaries[adapter])
        raw = await base.run_cli(account, executable, ("--version",), min(3, config.timeout))
        match = _VERSION.match(raw[:256].decode("utf-8", errors="replace"))
        if not match:
            raise CollectError("invalid_output")
        version = match.group(1)
        if adapter == "agy" and tuple(map(int, version.split("."))) < (1, 5, 22):
            return False, f"agy {version} requires an upgrade to >= 1.5.22. {_INSTALL[adapter]}"
        return True, f"{adapter} {version} OK"
    except CollectError as exc:
        code = exc.code
    except Exception:
        code = "cli_unavailable"
    return False, f"{adapter} {code}. Check {adapter} --version or install from {_INSTALL[adapter]}"


def _pick_probe_accounts(config: Config) -> dict[str, Account]:
    selected: dict[str, Account] = {}
    for account in config.accounts:
        current = selected.get(account.adapter)
        if current is None:
            selected[account.adapter] = account
        elif (
            account.adapter == "agy"
            and (current.profile is None or not current.profile.is_dir())
            and account.profile is not None
            and account.profile.is_dir()
        ):
            selected[account.adapter] = account
    return selected


async def doctor(config: Config) -> int:
    print("Config OK")
    if os.name == "posix":
        for account in config.accounts:
            if account.profile is not None and account.profile.is_dir():
                try:
                    mode = account.profile.stat().st_mode
                except OSError:
                    continue
                if mode & 0o077:
                    print(scrub(f"WARN {account.id} profile permissions are open; recommend chmod 700."))
    required = _pick_probe_accounts(config)
    checks = await asyncio.gather(*(_check_binary(a, config) for a in required.values()))
    healthy = True
    for ok, message in checks:
        print(scrub(message))
        healthy &= ok

    result = await get_account_quotas(config)
    for row in result["accounts"]:
        ident = row["providerInstanceId"]
        tag = f" [{row['plan']}]" if row.get("plan") else ""
        if row["status"] == "ok":
            summary = ", ".join(
                f"{w['pool']} {w['label']} {w['leftPercent']}%" for w in row["usage"]["windows"]
            )
            print(scrub(f"{ident}{tag} OK  {summary}"))
        else:
            healthy = False
            code = row["error"]
            print(scrub(f"{ident}{tag} {code}  {HINTS[code]}"))
            if code in {"cli_failed", "quota_unavailable", "profile_missing"}:
                print(f"See CLI setup options with {row['adapter']} --help")
    if not healthy:
        print("After fixing the issue, rerun t3-quota-mcp doctor.")
    return 0 if healthy else 1


class _Parser(argparse.ArgumentParser):
    def error(self, message: str):
        # argparse includes the offending value in its default diagnostics.
        super().error("Invalid arguments. Run t3-quota-mcp --help.")


def main(argv: list[str] | None = None) -> int:
    parser = _Parser(prog="t3-quota-mcp", description=__doc__)
    parser.add_argument("--version", action="version", version=f"%(prog)s {__version__}")
    sub = parser.add_subparsers(dest="command")
    check = sub.add_parser("doctor", help="Check local CLI installations and configured accounts.")
    check.add_argument("--config", metavar="PATH", help="Override the local account map.")
    args = parser.parse_args(argv)
    try:
        config = load_config(getattr(args, "config", None))
    except ConfigError as exc:
        if isinstance(exc, ConfigMissing):
            message = "Config missing. Copy accounts.example.json to ~/.config/t3-quota-mcp/accounts.json."
        else:
            message = f"Config invalid. {exc} Compare accounts.json with accounts.example.json."
        print(f"{message} Check T3_QUOTA_MCP_CONFIG if set.", file=sys.stderr)
        return 1 if args.command == "doctor" else 2

    if args.command == "doctor":
        try:
            return asyncio.run(doctor(config))
        except Exception:
            print("Diagnostics failed. Check the local installation.", file=sys.stderr)
            return 1
    create_server(config).run(transport="stdio")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
