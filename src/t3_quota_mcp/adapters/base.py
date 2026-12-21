"""Run external CLIs with explicit arguments, limited output and no prompts."""

import asyncio
import json
import os
import shutil
import signal
import subprocess
import urllib.request
from contextlib import suppress
from dataclasses import dataclass

from ..config import Account
from ..sanitize import CollectError


@dataclass(frozen=True)
class QuotaSnapshot:
    windows: list[dict]
    plan: str | None = None

OUTPUT_CAP = 1024 * 1024
_ENV = frozenset(
    "PATH HOME USERPROFILE USER USERNAME LOGNAME LANG LC_ALL LC_CTYPE TMP TEMP TMPDIR "
    "SYSTEMROOT WINDIR COMSPEC PATHEXT HTTPS_PROXY HTTP_PROXY ALL_PROXY NO_PROXY "
    "https_proxy http_proxy all_proxy no_proxy SSL_CERT_FILE SSL_CERT_DIR "
    "REQUESTS_CA_BUNDLE NODE_EXTRA_CA_CERTS".split()
)


def _add_proxies(env: dict[str, str]) -> None:
    def configured(key: str) -> bool:
        return bool(env.get(key) or env.get(key.lower()))

    proxies = {}
    if not configured("HTTPS_PROXY") or not configured("HTTP_PROXY"):
        # System proxy discovery is optional on hosts without network settings.
        with suppress(OSError, ValueError):
            proxies = urllib.request.getproxies()
        for scheme in ("https", "http"):
            key = scheme.upper() + "_PROXY"
            if not configured(key) and proxies.get(scheme):
                env[key] = proxies[scheme]
        if not any(configured(k) for k in ("ALL_PROXY", "HTTP_PROXY", "HTTPS_PROXY")):
            socks = proxies.get("socks") or proxies.get("socks5") or proxies.get("all")
            if socks:
                env["ALL_PROXY"] = socks

    bypass = []
    for value in (env.get("NO_PROXY"), env.get("no_proxy"), proxies.get("no"),
                  "127.0.0.1,localhost"):
        if value:
            bypass.extend(item.strip() for item in value.split(",") if item.strip())
    env["NO_PROXY"] = ",".join(dict.fromkeys(bypass))
    if "no_proxy" in env:
        env["no_proxy"] = env["NO_PROXY"]


def env_for(account: Account) -> dict[str, str]:
    env = {key: value for key, value in os.environ.items() if key in _ENV}
    env["NO_COLOR"] = "1"
    if account.adapter == "agy":
        if account.profile is None:
            raise CollectError("profile_missing")
        env.update(HOME=str(account.profile), USERPROFILE=str(account.profile),
                   AGY_CLI_FORCE_FILE_TOKEN_STORAGE="1")
    else:
        for key in ("CODEX_HOME", "XDG_CONFIG_HOME"):
            if key in os.environ:
                env[key] = os.environ[key]
    _add_proxies(env)
    return env


def resolve_binary(binary: str, env: dict[str, str] | None = None) -> str:
    """Resolve an executable via PATH/PATHEXT consistently across platforms."""
    search_path = env.get("PATH") if env is not None else os.environ.get("PATH")
    found = shutil.which(binary, path=search_path)
    if not found:
        raise CollectError("cli_missing")
    return os.path.abspath(found)


def _win_kernel32():
    # 显式声明 64 位 Win32 HANDLE 签名，避免 ctypes 默认按 32 位 c_int 截断句柄
    import ctypes

    k32 = ctypes.WinDLL("kernel32", use_last_error=True)
    k32.CreateJobObjectW.argtypes = [ctypes.c_void_p, ctypes.c_wchar_p]
    k32.CreateJobObjectW.restype = ctypes.c_void_p
    k32.OpenProcess.argtypes = [ctypes.c_uint32, ctypes.c_int, ctypes.c_uint32]
    k32.OpenProcess.restype = ctypes.c_void_p
    k32.AssignProcessToJobObject.argtypes = [ctypes.c_void_p, ctypes.c_void_p]
    k32.AssignProcessToJobObject.restype = ctypes.c_int
    k32.TerminateJobObject.argtypes = [ctypes.c_void_p, ctypes.c_uint32]
    k32.TerminateJobObject.restype = ctypes.c_int
    k32.CloseHandle.argtypes = [ctypes.c_void_p]
    k32.CloseHandle.restype = ctypes.c_int
    return k32


def _attach_job(pid: int) -> int | None:
    # 在 Windows 上绑定临时 Job Object，确保父进程先退出时仍能回收持有管道的孙进程
    if os.name != "nt":
        return None
    job = None
    handle = None
    try:
        k32 = _win_kernel32()
        job = k32.CreateJobObjectW(None, None)
        if not job:
            return None
        # PROCESS_SET_QUOTA (0x0100) | PROCESS_TERMINATE (0x0001)
        handle = k32.OpenProcess(0x0101, 0, pid)
        if not handle or not k32.AssignProcessToJobObject(job, handle):
            k32.CloseHandle(job)
            return None
        return int(job)
    except OSError:
        if job:
            with suppress(OSError):
                _win_kernel32().CloseHandle(job)
        return None
    finally:
        if handle:
            with suppress(OSError):
                _win_kernel32().CloseHandle(handle)


def _close_job(job: int | None) -> None:
    if job and os.name == "nt":
        with suppress(OSError):
            _win_kernel32().CloseHandle(job)


async def _stop(proc: asyncio.subprocess.Process, job: int | None = None) -> None:
    # 父进程可能已先退出但孙进程仍持有 stdout，需要无条件清理整棵进程树
    if os.name == "posix":
        with suppress(OSError):
            os.killpg(proc.pid, signal.SIGKILL)
    elif os.name == "nt":
        job_terminated = False
        if job:
            with suppress(OSError):
                job_terminated = bool(_win_kernel32().TerminateJobObject(job, 1))
        # 独立捕获 taskkill 异常，确保即便失败或超时也不会跳过 proc.kill() 兜底
        if not job_terminated and proc.returncode is None:
            with suppress(OSError, subprocess.SubprocessError):
                subprocess.run(
                    ["taskkill", "/T", "/F", "/PID", str(proc.pid)],
                    stdin=subprocess.DEVNULL,
                    stdout=subprocess.DEVNULL,
                    stderr=subprocess.DEVNULL,
                    timeout=2,
                    check=False,
                )
        if proc.returncode is None:
            with suppress(OSError):
                proc.kill()
    elif proc.returncode is None:
        with suppress(OSError):
            proc.kill()
    with suppress(TimeoutError, OSError):
        async with asyncio.timeout(1):
            # Drain an already buffered pipe so the asyncio transport can close.
            while await proc.stdout.read(65536):
                pass
            await proc.wait()


async def run_cli(account: Account, binary: str, args: tuple[str, ...], timeout: float) -> bytes:
    proc = None
    job = None
    env = env_for(account)
    executable = resolve_binary(binary, env)
    extra: dict[str, object] = {}
    if os.name == "posix":
        extra["start_new_session"] = True
    elif os.name == "nt":
        extra["creationflags"] = getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0)
    try:
        async with asyncio.timeout(timeout):
            proc = await asyncio.create_subprocess_exec(
                executable, *args, env=env,
                stdin=asyncio.subprocess.DEVNULL,
                stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.DEVNULL,
                **extra,
            )
            job = _attach_job(proc.pid)
            output = bytearray()
            while chunk := await proc.stdout.read(min(65536, OUTPUT_CAP + 1 - len(output))):
                output.extend(chunk)
                if len(output) > OUTPUT_CAP:
                    raise CollectError("output_too_large")
            if await proc.wait() != 0:
                raise CollectError("cli_failed")
            return bytes(output)
    except TimeoutError:
        raise CollectError("timeout") from None
    except FileNotFoundError:
        raise CollectError("cli_missing") from None
    except (OSError, ValueError):
        raise CollectError("cli_unavailable") from None
    finally:
        try:
            if proc is not None and (proc.returncode is None or not proc.stdout.at_eof()):
                await _stop(proc, job)
        finally:
            _close_job(job)


async def read_json(account: Account, binary: str, args: tuple[str, ...], timeout: float):
    raw = await run_cli(account, binary, args, timeout)
    try:
        return json.loads(raw)
    except (ValueError, RecursionError):
        raise CollectError("invalid_output") from None
