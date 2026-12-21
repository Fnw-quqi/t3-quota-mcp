"""Offline adapter, process, cache and MCP contract tests."""

import asyncio
import json
import os
from pathlib import Path
import subprocess
import sys
import time
import urllib.request

import pytest
from mcp.server.fastmcp.exceptions import ToolError

from t3_quota_mcp import server
from t3_quota_mcp.adapters import agy, base, codexbar
from t3_quota_mcp.config import CONFIG_CAP, Account, Config, ConfigError, load_config
from t3_quota_mcp.sanitize import CollectError, scrub

FIXTURES = Path(__file__).parent / "fixtures"
CODEX = {"providerInstanceId": "codex", "adapter": "codexbar"}
ACCOUNT = Account("codex", "Codex", "codexbar")
MARKER = "hidden@example.invalid"


def fixture(name):
    return json.loads((FIXTURES / f"{name}_usage.json").read_text(encoding="utf-8"))


@pytest.fixture(autouse=True)
def no_system_proxies(monkeypatch):
    for key in ("HTTP_PROXY", "HTTPS_PROXY", "NO_PROXY", "ALL_PROXY"):
        monkeypatch.delenv(key, raising=False)
        monkeypatch.delenv(key.lower(), raising=False)
    monkeypatch.setattr(urllib.request, "getproxies", lambda: {})


def test_codex_windows_and_monthly_precedence():
    data = fixture("codexbar")
    data[0].update(identity={"accountEmail": MARKER}, loginMethod=MARKER)
    data[0]["usage"]["accountEmail"] = MARKER
    data[0]["credits"]["codexCreditLimit"]["title"] = MARKER
    got = codexbar.parse_codex(data)
    assert codexbar.parse_codex_plan(data) == "team"
    assert got == [
        {"label": "5-hour", "pool": "default", "leftPercent": 89, "resetsAt": "2036-02-03T04:05:06Z"},
        {"label": "Weekly", "pool": "default", "leftPercent": 83, "resetsAt": "2036-02-09T00:00:00Z"},
        {"label": "Monthly credits", "pool": "credits", "leftPercent": 77, "resetsAt": "2036-03-01T00:00:00Z"},
    ]
    data[0]["usage"]["planObservation"]["rawPlan"] = MARKER
    assert codexbar.parse_codex_plan(data) is None
    data[0]["usage"]["planObservation"]["rawPlan"] = "sk-" + "secretvalue"
    assert codexbar.parse_codex_plan(data) is None
    del data[0]["usage"]["planObservation"]
    data[0]["usage"]["plan"] = "plus"
    assert codexbar.parse_codex_plan(data) == "plus"
    monthly = data[0]["credits"]["codexCreditLimit"]
    del monthly["remainingPercent"]
    assert codexbar.parse_codex(data)[-1]["leftPercent"] == 76.625
    monthly["limit"] = 0
    assert codexbar.parse_codex(data) == got[:2]
    del data[0]["credits"]
    assert codexbar.parse_codex(data) == got[:2]


def test_codex_zero_percent_tertiary_and_timezone():
    data = fixture("codexbar")
    data[0]["credits"]["codexCreditLimit"]["remainingPercent"] = 0
    data[0]["usage"]["tertiary"] = {"usedPercent": 9.333333, "resetsAt": "2036-02-03T08:00:00+08:00"}
    got = codexbar.parse_codex(data)
    assert got[-1]["leftPercent"] == 0
    assert got[2] == {"label": "Tertiary", "pool": "default",
                      "leftPercent": 90.6667, "resetsAt": "2036-02-03T00:00:00Z"}


def test_agy_real_layout_order_and_missing_resets():
    data = fixture("agy")
    first, second = data["command"]["data"]["groups"]
    first["id"] = "opaque"
    second["id"] = "opaque"
    windows = agy.parse_agy(data)
    assert [(w["pool"], w["label"], w["leftPercent"], w["resetsAt"]) for w in windows] == [
        ("gemini", "5-hour", 100, "2036-02-03T13:06:54Z"),
        ("gemini", "Weekly", 93.7, "2036-02-09T02:29:26Z"),
        ("claude-gpt", "5-hour", 100, None),
        ("claude-gpt", "Weekly", 100, None),
    ]


@pytest.mark.parametrize(("fields", "pool"), [
    ({"name": "Public Gemini Models", "id": "3p"}, "gemini"),
    ({"name": "", "label": "opaque", "model_group": "third-party"}, "claude-gpt"),
    ({"name": "opaque", "label": "  ", "id": "3p-weekly"}, "claude-gpt"),
    ({"group_title": 3, "group": "A GPT pool"}, "claude-gpt"),
    ({"id": MARKER}, "group-1"),
])
def test_agy_pool_and_label_fallback(fields, pool):
    group = dict(fields, buckets=[
        {"window": "opaque", "name": "Weekly Limit Remaining", "remaining_fraction": 0},
        {"name": "Five Hour Limit Remaining", "remaining_fraction": 0.123456789},
        {"name": MARKER, "reset_time": MARKER, "remaining_fraction": 1},
    ])
    got = agy.parse_agy({"command": {"data": {"groups": [group]}}})
    assert all(w["pool"] == pool for w in got)
    assert [(w["label"], w["leftPercent"]) for w in got] == [
        ("5-hour", 12.3457), ("Weekly", 0), ("Window 3", 100),
    ]
    assert MARKER not in json.dumps(got)


def test_agy_period_aliases():
    short = ["5h", "5-hour", "5_hour", "5_hours", "rolling_5_hour", "five_hour"]
    long = ["weekly", "week", "7d", "7_day", "rolling_7_day"]
    group = {"buckets": [{"window": p, "remaining_fraction": 1} for p in long + short]}
    got = agy.parse_agy({"command": {"data": {"groups": [group]}}})
    assert [w["label"] for w in got] == ["5-hour"] * len(short) + ["Weekly"] * len(long)


@pytest.mark.parametrize("value", [-1, 101, True, "50", None, float("nan"), float("inf"), [], {}])
def test_invalid_numbers_do_not_turn_into_quota(value):
    assert not codexbar.parse_codex([{"usage": {"primary": {"usedPercent": value}}}])
    group = {"buckets": [{"remaining_fraction": value}]}
    assert not agy.parse_agy({"command": {"data": {"groups": [group]}}})


def test_allowlist_and_proxy_fallback(monkeypatch, tmp_path):
    blocked = ("GEMINI_HOME", "ANTIGRAVITY_APP_DATA_DIR", "ANTIGRAVITY_AGENTAPI_EXE",
               "ANTIGRAVITY_SOURCE_METADATA", "SSH_CONNECTION", "SSH_CLIENT", "SSH_TTY",
               "BROWSER", "CODEX_HOME", "XDG_CONFIG_HOME", "OTHER_SECRET")
    for key in blocked:
        monkeypatch.setenv(key, "hidden")
    monkeypatch.setenv("no_proxy", "example.invalid")
    monkeypatch.setattr(urllib.request, "getproxies", lambda: {
        "https": "http://secure.example.invalid", "http": "http://plain.example.invalid",
    })
    env = base.env_for(Account("a", "A", "agy", tmp_path))
    assert not set(blocked).intersection(env)
    assert env["HOME"] == env["USERPROFILE"] == str(tmp_path)
    assert env["AGY_CLI_FORCE_FILE_TOKEN_STORAGE"] == env["NO_COLOR"] == "1"
    assert env["HTTPS_PROXY"] == "http://secure.example.invalid"
    assert env["HTTP_PROXY"] == "http://plain.example.invalid"
    assert set(env["NO_PROXY"].split(",")) == {"example.invalid", "127.0.0.1", "localhost"}
    assert env.get("no_proxy", env["NO_PROXY"]) == env["NO_PROXY"]
    assert base.env_for(ACCOUNT)["CODEX_HOME"] == "hidden"


def test_proxy_precedence_and_socks(monkeypatch):
    monkeypatch.setattr(urllib.request, "getproxies", lambda: {"socks": "socks5://example.invalid"})
    assert base.env_for(ACCOUNT)["ALL_PROXY"] == "socks5://example.invalid"
    monkeypatch.setenv("https_proxy", "https://preferred.example.invalid")
    monkeypatch.setattr(urllib.request, "getproxies", lambda: {"https": "ignored", "http": "inherited"})
    env = base.env_for(ACCOUNT)
    assert env.get("https_proxy", env.get("HTTPS_PROXY")) == "https://preferred.example.invalid"
    assert "ignored" not in env.values()
    assert env["HTTP_PROXY"] == "inherited"
    monkeypatch.setenv("HTTP_PROXY", "explicit")
    monkeypatch.setattr(urllib.request, "getproxies", lambda: pytest.fail("unnecessary lookup"))
    assert base.env_for(ACCOUNT)["HTTP_PROXY"] == "explicit"


def write_config(tmp_path, accounts, **settings):
    target = tmp_path / "accounts.json"
    target.write_text(json.dumps({"accounts": accounts, **settings}), encoding="utf-8")
    return target


def profile(ident, path):
    return {"providerInstanceId": ident, "adapter": "agy", "profileDir": str(path)}


def test_config_precedence_expansion_and_single_adapters(monkeypatch, tmp_path):
    for key in ("USERPROFILE", "HOME"):
        monkeypatch.setenv(key, str(tmp_path))
    default = tmp_path / ".config" / "t3-quota-mcp"
    default.mkdir(parents=True)
    write_config(default, [dict(CODEX, provider="codex")])
    monkeypatch.delenv("T3_QUOTA_MCP_CONFIG", raising=False)
    config = load_config()
    assert (config.ttl, config.cooldown, config.timeout) == (60, 10, 10)
    path = write_config(tmp_path, [profile("a", "~/profiles/a")], schemaVersion="1.0",
                        binaries={"agy": "~/bin/agy"})
    monkeypatch.setenv("T3_QUOTA_MCP_CONFIG", str(path))
    config = load_config()
    assert config.accounts[0].profile == (tmp_path / "profiles/a").resolve()
    assert config.binaries["agy"] == str(tmp_path / "bin/agy")
    assert load_config(default / "accounts.json").accounts[0].id == "codex"


def test_invalid_config_never_echoes_values(tmp_path):
    a = tmp_path / "profile"
    bad = [
        [], [CODEX] * 25, [CODEX, CODEX], [dict(CODEX, provider="other")],
        [CODEX, dict(CODEX, providerInstanceId="second")], [dict(CODEX, profileDir=str(a))],
        [dict(CODEX, displayName=MARKER)], [dict(CODEX, id="mismatch")],
        [dict(CODEX, plan=MARKER)], [dict(CODEX, plan="sk-" + "secretvalue")], [dict(CODEX, plan="   ")],
        [dict(CODEX, providerInstanceId="sk-" + "example")], [dict(CODEX, secret=MARKER)],
        [profile("a", Path.home())], [profile("a", "relative")], [profile("a", a), profile("b", a)],
        [profile("a", a), profile("b", a / "nest")], [profile("a", a / "nest"), profile("b", a)],
    ]
    for accounts in bad:
        with pytest.raises(ConfigError) as exc:
            load_config(write_config(tmp_path, accounts))
        assert MARKER not in str(exc.value) and str(tmp_path) not in str(exc.value)
    for settings in ({"cacheTtlSec": True}, {"perAccountTimeoutSec": 121}, {"schemaVersion": False},
                     {"minRefreshIntervalSec": 0}, {"cacheTtlSec": 5, "minRefreshIntervalSec": 10},
                     {"binaries": {"agy": "-x"}}, {"extra": MARKER}):
        with pytest.raises(ConfigError):
            load_config(write_config(tmp_path, [CODEX], **settings))
    path = write_config(tmp_path, [CODEX])
    for data in (b" " * (CONFIG_CAP + 1), b'{"accounts":[],"accounts":[]}', b"\xff"):
        path.write_bytes(data)
        with pytest.raises(ConfigError):
            load_config(path)


def test_secondary_scrubber(tmp_path):
    for secret in ("Bearer", "ya29.", "sk-", "ghp_", "ghu_", "gho_", "ghs_", "ghr_", "eyJ", MARKER):
        raw = secret + "examplevalue"
        assert scrub(raw) == "[redacted]"
    for benign in ("account-1", "task-1", "desk-mac", "flask-app"):
        assert scrub(benign) == benign
    path = write_config(tmp_path, [
        {"providerInstanceId": "task-1", "displayName": "desk-mac", "adapter": "codexbar"},
    ])
    loaded = load_config(path)
    assert loaded.accounts[0].id == "task-1" and loaded.accounts[0].label == "desk-mac"


def test_resolve_binary_consistency(tmp_path):
    assert base.resolve_binary(sys.executable) == os.path.abspath(sys.executable)
    with pytest.raises(CollectError) as exc:
        base.resolve_binary(str(tmp_path / "does-not-exist-cli"))
    assert exc.value.code == "cli_missing"


def test_four_real_subprocesses_and_failed_profile(monkeypatch, tmp_path):
    # Use the current interpreter as a synthetic CLI, including on Windows.
    spawn = asyncio.create_subprocess_exec
    program = """
import json, os, sys
from pathlib import Path
assert sys.stdin.read() == ""
assert os.environ["NO_COLOR"] == "1"
assert "GEMINI_HOME" not in os.environ
assert "SSH_CONNECTION" not in os.environ
if sys.argv[1] == "usage":
    assert sys.argv[1:] == ["usage", "--provider", "codex", "--format", "json"]
    print(json.dumps([{"usage": {"primary": {"usedPercent": 16}}, "identity": %r}]))
else:
    assert sys.argv[1:] == ["--no-server", "usage", "--json"]
    assert os.environ["AGY_CLI_FORCE_FILE_TOKEN_STORAGE"] == "1"
    assert os.environ["HOME"] == os.environ["USERPROFILE"]
    profile = Path(os.environ["HOME"])
    if (profile / "fail").exists():
        print(%r, file=sys.stderr)
        sys.exit(2)
    fraction = {"a": 0.2, "b": 0.4, "c": 0.6}[profile.name]
    group = {"name": "Gemini Models", "buckets": [{"window": "5h", "remaining_fraction": fraction}]}
    print(json.dumps({"command": {"data": {"groups": [group]}}}))
""" % (MARKER, MARKER)

    async def launch(exe, *args, **kwargs):
        assert exe == sys.executable
        assert kwargs["stderr"] == kwargs["stdin"] == asyncio.subprocess.DEVNULL
        assert bool(kwargs.get("start_new_session")) == (os.name == "posix")
        return await spawn(exe, "-I", "-S", "-B", "-c", program, *args, **kwargs)

    monkeypatch.setattr(asyncio, "create_subprocess_exec", launch)
    monkeypatch.setenv("GEMINI_HOME", MARKER)
    monkeypatch.setenv("SSH_CONNECTION", MARKER)
    accounts = [CODEX]
    for key in "abc":
        (tmp_path / key).mkdir()
        accounts.append(profile(key, tmp_path / key))
    path = write_config(tmp_path, accounts, binaries=dict.fromkeys(("codexbar", "agy"), sys.executable))
    result = asyncio.run(server.get_account_quotas(load_config(path)))
    assert [r["providerInstanceId"] for r in result["accounts"]] == ["codex", "a", "b", "c"]
    assert [r["usage"]["windows"][0]["leftPercent"] for r in result["accounts"]] == [84, 20, 40, 60]
    assert MARKER not in json.dumps(result)
    (tmp_path / "b" / "fail").touch()
    result = asyncio.run(server.get_account_quotas(load_config(path), ["b", "c", "c"]))
    failed, ok = result["accounts"]
    assert failed["status"] == "unknown" and failed["usage"] is None
    assert failed["error"] == "cli_failed" and ok["status"] == "ok"
    assert MARKER not in json.dumps(result) and str(tmp_path) not in json.dumps(result)


@pytest.mark.parametrize(("program", "error"), [
    ("import time; time.sleep(30)", "timeout"),
    ("import sys; sys.stdout.buffer.write(b'x' * 1048577)", "output_too_large"),
    ("print('not json')", "invalid_output"),
])
def test_runner_limits_reap_children(monkeypatch, program, error):
    spawn = asyncio.create_subprocess_exec
    children = []

    async def capture(*args, **kwargs):
        proc = await spawn(*args, **kwargs)
        children.append(proc)
        return proc

    monkeypatch.setattr(asyncio, "create_subprocess_exec", capture)
    timeout = 1 if error == "timeout" else 10
    with pytest.raises(CollectError) as exc:
        asyncio.run(base.read_json(ACCOUNT, sys.executable, ("-I", "-S", "-B", "-c", program), timeout))
    assert exc.value.code == error
    assert len(children) == 1 and children[0].returncode is not None


def _process_dead(pid: int) -> bool:
    if os.name == "nt":
        import ctypes

        k32 = ctypes.WinDLL("kernel32", use_last_error=True)
        k32.OpenProcess.argtypes = [ctypes.c_uint32, ctypes.c_int, ctypes.c_uint32]
        k32.OpenProcess.restype = ctypes.c_void_p
        k32.WaitForSingleObject.argtypes = [ctypes.c_void_p, ctypes.c_uint32]
        k32.WaitForSingleObject.restype = ctypes.c_uint32
        k32.CloseHandle.argtypes = [ctypes.c_void_p]
        k32.CloseHandle.restype = ctypes.c_int
        # SYNCHRONIZE (0x00100000)
        handle = k32.OpenProcess(0x00100000, 0, pid)
        if not handle:
            return True
        try:
            return k32.WaitForSingleObject(handle, 2000) == 0
        finally:
            k32.CloseHandle(handle)
    deadline = time.monotonic() + 2
    while time.monotonic() < deadline:
        try:
            os.kill(pid, 0)
        except ProcessLookupError:
            return True
        except PermissionError:
            return False
        time.sleep(0.05)
    return False


def test_grandchild_holding_stdout_is_reaped_on_timeout(tmp_path):
    pid_file = tmp_path / "grandchild.pid"
    # 父进程启动一个继承 stdout 管道的孙进程后立即退出，验证超时清理可回收孙进程
    parent_script = (
        "import pathlib, subprocess, sys; "
        "p = subprocess.Popen([sys.executable, '-I', '-S', '-B', '-c', 'import time; time.sleep(30)']); "
        f"pathlib.Path({str(pid_file)!r}).write_text(str(p.pid), encoding='utf-8')"
    )
    started = time.monotonic()
    with pytest.raises(CollectError) as exc:
        asyncio.run(base.read_json(ACCOUNT, sys.executable, ("-I", "-B", "-c", parent_script), 0.8))
    elapsed = time.monotonic() - started
    assert exc.value.code == "timeout"
    assert elapsed < 5
    gc_pid = int(pid_file.read_text(encoding="utf-8").strip())
    assert _process_dead(gc_pid)


@pytest.mark.parametrize("err", [
    FileNotFoundError("taskkill missing"),
    subprocess.TimeoutExpired(["taskkill"], 2),
])
def test_windows_stop_falls_back_to_kill_when_taskkill_fails(monkeypatch, err):
    class FakeStdout:
        async def read(self, _n: int) -> bytes:
            return b""

    class FakeProc:
        pid = 12345
        returncode = None
        stdout = FakeStdout()

        def __init__(self):
            self.killed = False

        def kill(self):
            self.killed = True
            self.returncode = -9

        async def wait(self):
            return self.returncode

    def boom(*_args, **_kwargs):
        raise err

    proc = FakeProc()
    monkeypatch.setattr(base.os, "name", "nt")
    monkeypatch.setattr(base.subprocess, "run", boom)
    asyncio.run(base._stop(proc, job=None))
    assert proc.killed


def test_ttl_cooldown_stale_and_recovery(monkeypatch):
    config = Config((ACCOUNT,), {"codexbar": "fixture"})
    calls = []
    now = 0

    class Clock:
        @staticmethod
        def monotonic():
            return now

    async def fake(*args):
        calls.append(now)
        if len(calls) == 2:
            raise CollectError("timeout")
        return codexbar.parse_codex(fixture("codexbar"))

    def query(force=False):
        return asyncio.run(server.get_account_quotas(config, force_refresh=force))["accounts"][0]

    monkeypatch.setattr(server, "time", Clock)
    monkeypatch.setattr(codexbar, "collect", fake)
    first = query()
    assert first["status"] == "ok" and not first["cached"]
    first["usage"]["windows"].clear()
    now = 9
    assert query(True)["cached"]
    now = 59
    saved = query()["usage"]
    assert len(saved["windows"]) == 3
    assert calls == [0]
    now = 60
    stale = query()
    assert stale["status"] == "stale" and stale["cached"] and stale["error"] == "timeout"
    assert stale["usage"] == saved
    now = 69
    assert query(True) == stale
    now = 70
    assert query()["status"] == "ok"
    now = 80
    assert not query(True)["cached"]
    assert calls == [0, 60, 70, 80]


def test_concurrent_forced_queries_share_one_call(monkeypatch):
    config = Config((ACCOUNT,), {"codexbar": "fixture"})
    calls = 0

    async def fake(*args):
        nonlocal calls
        calls += 1
        await asyncio.sleep(0)
        return codexbar.parse_codex(fixture("codexbar"))

    async def exercise():
        queries = [server.get_account_quotas(config, force_refresh=True) for _ in range(12)]
        return await asyncio.gather(*queries)

    monkeypatch.setattr(codexbar, "collect", fake)
    results = asyncio.run(exercise())
    assert calls == 1
    assert sum(not r["accounts"][0]["cached"] for r in results) == 1


def test_concurrent_accounts_unknown_and_cooldown(monkeypatch, tmp_path):
    accounts = (ACCOUNT, Account("a", "A", "agy", tmp_path))
    config = Config(accounts, {"codexbar": "fixture", "agy": "fixture"})
    started = asyncio.Event()
    calls = []

    async def broken(*args):
        calls.append(1)
        await asyncio.wait_for(started.wait(), 2)
        raise RuntimeError(MARKER)

    async def healthy(*args):
        started.set()
        return agy.parse_agy(fixture("agy"))

    monkeypatch.setattr(codexbar, "collect", broken)
    monkeypatch.setattr(agy, "collect", healthy)
    result = asyncio.run(server.get_account_quotas(config))
    failed, ok = result["accounts"]
    assert started.is_set() and ok["status"] == "ok"
    assert failed["status"] == "unknown" and failed["error"] == "internal_error"
    assert not failed["cached"] and MARKER not in json.dumps(result)
    again = asyncio.run(server.get_account_quotas(config, ["codex"], force_refresh=True))
    assert again["accounts"] == [failed] and len(calls) == 1


def test_plan_auto_detect_precedence_and_static_fallback(monkeypatch, tmp_path):
    (tmp_path / "p1").mkdir()
    path = write_config(tmp_path, [
        dict(CODEX, plan="static-codex"),
        dict(profile("agy-1", tmp_path / "p1"), plan="AI Ultra 20x"),
    ])
    config = load_config(path)

    async def fake_codex(*args):
        return base.QuotaSnapshot(windows=codexbar.parse_codex(fixture("codexbar")), plan="team")

    async def fake_agy(*args):
        return agy.parse_agy(fixture("agy"))

    monkeypatch.setattr(codexbar, "collect", fake_codex)
    monkeypatch.setattr(agy, "collect", fake_agy)
    result = asyncio.run(server.get_account_quotas(config))
    by_id = {row["providerInstanceId"]: row for row in result["accounts"]}
    assert by_id["codex"]["plan"] == "team"
    assert by_id["agy-1"]["plan"] == "AI Ultra 20x"


def test_mcp_contract_and_redacted_errors(monkeypatch):
    app = server.create_server(Config((ACCOUNT,), {"codexbar": "fixture"}))

    async def exercise():
        tool, = await app.list_tools()
        assert tool.name == "get_account_quotas"
        assert set(tool.inputSchema["properties"]) == {"instance_ids", "force_refresh"}
        hints = tool.annotations
        assert hints.title == "Get subscription quotas" and hints.readOnlyHint
        assert not hints.destructiveHint and hints.idempotentHint and hints.openWorldHint
        response = await app.call_tool(tool.name, {"instance_ids": []})
        assert "schemaVersion" in str(response)
        for arguments in (
            {"instance_ids": [MARKER]}, {"instance_ids": [1]}, {"instance_ids": "codex"},
            {"instance_ids": ["absent"]}, {"force_refresh": MARKER}, {"extra": MARKER},
        ):
            with pytest.raises(ToolError) as exc:
                await app.call_tool(tool.name, arguments)
            assert str(exc.value) == "The quota query failed."

        async def broken(*args):
            raise RuntimeError(MARKER)

        monkeypatch.setattr(server, "get_account_quotas", broken)
        with pytest.raises(ToolError) as exc:
            await app.call_tool(tool.name, {})
        assert MARKER not in str(exc.value)

    asyncio.run(exercise())
