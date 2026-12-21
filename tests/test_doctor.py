"""Exercise diagnostics without executing installed provider binaries."""

import json
from pathlib import Path
import sys

import pytest

from t3_quota_mcp import cli
from t3_quota_mcp.adapters import base
from t3_quota_mcp.sanitize import CollectError

MARKER = "diagnostic@example.invalid"
TOKEN = "ya29." + "example-opaque-value"
FIXTURES = Path(__file__).parent / "fixtures"


@pytest.fixture
def config(tmp_path):
    (tmp_path / "a").mkdir()
    path = tmp_path / "accounts.json"
    path.write_text(json.dumps({
        "binaries": {"agy": sys.executable, "codexbar": sys.executable},
        "accounts": [
            {"adapter": "codexbar", "providerInstanceId": "codex"},
            {"adapter": "agy", "providerInstanceId": "a", "profileDir": str(tmp_path / "a"), "plan": "AI Ultra 20x"},
        ],
    }), encoding="utf-8")
    return path


@pytest.fixture
def fake_cli(monkeypatch):
    calls = []

    async def run(account, binary, args, timeout):
        calls.append((account.adapter, args))
        if args == ("--version",):
            assert timeout <= 3
            version = "agy 1.6.1" if account.adapter == "agy" else "CodexBar 0.87.0"
            return f"{version} {MARKER}\n{TOKEN}".encode()
        raw = (FIXTURES / f"{account.adapter}_usage.json").read_bytes()
        data = json.loads(raw)
        target = data[0] if isinstance(data, list) else data
        target.update(accountEmail=MARKER, identity=TOKEN, loginMethod=MARKER)
        return json.dumps(data).encode()

    monkeypatch.setattr(base, "run_cli", run)
    return calls


def diagnose(path, capsys, expected):
    assert cli.main(["doctor", "--config", str(path)]) == expected
    captured = capsys.readouterr()
    output = captured.out + captured.err
    assert MARKER not in output and TOKEN not in output
    assert str(path.parent) not in output and str(path) not in output
    return output


def test_healthy(config, fake_cli, capsys):
    output = diagnose(config, capsys, 0)
    assert "Config OK" in output and "agy 1.6.1 OK" in output and "codexbar 0.87.0 OK" in output
    assert "codex [team] OK" in output and "5-hour 89%" in output and "Weekly 83%" in output
    assert "Monthly credits 77%" in output and "a [AI Ultra 20x] OK" in output and "Weekly 93.7%" in output
    assert len(fake_cli) == 4


def test_config_errors_no_data(tmp_path, capsys):
    path = tmp_path / MARKER
    assert "accounts.example.json" in diagnose(path, capsys, 1)
    path.write_text(json.dumps({"accounts": [{"displayName": TOKEN}]}), encoding="utf-8")
    assert "Config invalid" in diagnose(path, capsys, 1)


def test_missing_cli_only_configured_adapter(tmp_path, capsys, monkeypatch):
    path = tmp_path / "accounts.json"
    path.write_text(json.dumps({
        "binaries": {"codexbar": str(tmp_path / "absent-cli")},
        "accounts": [{"adapter": "codexbar", "providerInstanceId": "codex"}],
    }), encoding="utf-8")
    monkeypatch.setattr(base.urllib.request, "getproxies", lambda: {})
    output = diagnose(path, capsys, 1)
    assert "cli_missing" in output and "github.com/steipete/CodexBar" in output
    assert "agy" not in output


def test_missing_profile_independent(config, fake_cli, capsys):
    config.parent.joinpath("a").rmdir()
    output = diagnose(config, capsys, 1)
    assert "a [AI Ultra 20x] profile_missing" in output and "codex [team] OK" in output
    assert ("agy", ("--no-server", "usage", "--json")) not in fake_cli


def test_open_profile_permissions_warn_on_posix(config, fake_cli, capsys):
    if sys.platform == "win32":
        pytest.skip("POSIX permission check")
    profile_dir = config.parent / "a"
    profile_dir.chmod(0o755)
    output = diagnose(config, capsys, 0)
    assert "WARN a profile permissions" in output and "chmod 700" in output
    profile_dir.chmod(0o700)
    clean_output = diagnose(config, capsys, 0)
    assert "WARN a profile permissions" not in clean_output


@pytest.mark.parametrize("error", ["timeout", "quota_unavailable", "cli_failed", "invalid_output"])
def test_failed_probe_keeps_healthy_account(config, fake_cli, capsys, monkeypatch, error):
    real_fake = base.run_cli

    async def fail(account, binary, args, timeout):
        if account.adapter == "agy" and args != ("--version",):
            if error == "quota_unavailable":
                return b"{}"
            if error == "invalid_output":
                return TOKEN.encode()
            raise CollectError(error)
        return await real_fake(account, binary, args, timeout)

    monkeypatch.setattr(base, "run_cli", fail)
    output = diagnose(config, capsys, 1)
    assert f"a [AI Ultra 20x] {error}" in output and "codex [team] OK" in output and "t3-quota-mcp doctor" in output


@pytest.mark.parametrize("version", ["1.5.21", MARKER, TOKEN])
def test_invalid_or_outdated_version_fails_check(config, fake_cli, capsys, monkeypatch, version):
    real_fake = base.run_cli

    async def old(account, binary, args, timeout):
        if account.adapter == "agy" and args == ("--version",):
            return version.encode()
        return await real_fake(account, binary, args, timeout)

    monkeypatch.setattr(base, "run_cli", old)
    output = diagnose(config, capsys, 1)
    assert "antigravity.google" in output and "codex [team] OK" in output


def test_cli_version_and_stdio_default(config, monkeypatch, capsys):
    with pytest.raises(SystemExit) as exc:
        cli.main(["--version"])
    assert exc.value.code == 0
    assert capsys.readouterr().out.strip() == "t3-quota-mcp 0.1.0"
    monkeypatch.setenv("T3_QUOTA_MCP_CONFIG", str(config))
    calls = []

    class Stub:
        def run(self, *, transport):
            calls.append(transport)

    monkeypatch.setattr(cli, "create_server", lambda _: Stub())
    assert cli.main([]) == 0
    assert calls == ["stdio"]
    assert not capsys.readouterr().out
