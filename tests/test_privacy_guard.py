"""Scan public text without displaying a match or the private denylist."""

from ipaddress import IPv4Address
import os
from pathlib import Path
import re

import pytest

ROOT = Path(__file__).resolve().parents[1]
SKIP_FILES = {".DS_Store", "Thumbs.db"}
SKIP_DIRS = {".venv", ".pytest_cache", ".ruff_cache", ".git", "__pycache__", "build", "dist"}
HOME_PATH = re.compile(
    r"(?:/(?:Users|home)/|[a-z]:[\\/]+Users[\\/]+)(?!example(?:[\\/]|[^\w.-]|$))[\w.-]+",
    re.IGNORECASE,
)
CLOUD_PATH = re.compile(r"Library[\\/]+CloudStorage[\\/]+", re.IGNORECASE)
EMAIL = re.compile(r"[\w.%+-]+@([\w-]+(?:\.[\w-]+)+)")
PUBLIC_DOMAINS = {
    "example.com", "example.org", "example.net", "example.invalid", "users.noreply.github.com",
}
IPV4 = re.compile(r"(?<![\d.])(?:\d{1,3}\.){3}\d{1,3}(?!\d)")
TOKEN = re.compile(
    r"(?:sk-|ya29\.|gh[pousr]_|github_pat_|Bearer\s+)[\w.-]{8,}"
    r"|eyJ[\w-]{6,}\.[\w-]+\.[\w-]+"
    r"|(?:AKIA|ASIA)[A-Z0-9]{16}|AIza[\w-]{30,}"
    r"""|(?:api[_-]?key|access[_-]?token|refresh[_-]?token|client[_-]?secret|password)"""
    r"""["']?\s*[:=]\s*["']?[a-z0-9_./+=-]{12,}""",
    re.IGNORECASE,
)
PRIVATE_KEY = re.compile(r"-----BEGIN (?:[A-Z0-9]+ )*PRIVATE KEY-----")


def findings(text: str, denylist: tuple[str, ...] = ()) -> set[str]:
    problems = set()
    for rule, pattern in (
        ("local home", HOME_PATH), ("cloud path", CLOUD_PATH),
        ("token", TOKEN), ("private key", PRIVATE_KEY),
    ):
        if pattern.search(text):
            problems.add(rule)
    if any(domain.lower() not in PUBLIC_DOMAINS for domain in EMAIL.findall(text)):
        problems.add("email")
    for value in IPV4.findall(text):
        try:
            address = IPv4Address(value)
        except ValueError:
            continue
        if address.is_private and not address.is_loopback:
            problems.add("private IPv4")
    if denylist and any(word.casefold() in text.casefold() for word in denylist):
        problems.add("local denylist")
    return problems


def public_files():
    for path in sorted(ROOT.iterdir()):
        if path.is_file() and path.name not in SKIP_FILES and path.suffix not in {".pyc", ".pyo"}:
            yield path
    for folder in ("src", "tests", "docs", ".github"):
        base_dir = ROOT / folder
        if not base_dir.is_dir():
            continue
        for path in sorted(base_dir.rglob("*")):
            if any(part in SKIP_DIRS or part.endswith(".egg-info") for part in path.parts):
                continue
            if path.name in SKIP_FILES:
                continue
            if path.is_file() and path.suffix not in {".pyc", ".pyo"}:
                yield path


def test_repository_privacy():
    terms = os.getenv("T3_QUOTA_MCP_PRIVACY_DENYLIST", "").split(",")
    denylist = tuple(term.strip() for term in terms if term.strip())
    failures = []
    for path in public_files():
        try:
            text = path.read_text(encoding="utf-8")
        except UnicodeDecodeError:
            failures.append(f"{path.relative_to(ROOT)} requires binary review")
            continue
        for rule in sorted(findings(text, denylist)):
            failures.append(f"{path.relative_to(ROOT)} ({rule})")
    if failures:
        pytest.fail("Review potential private data in " + ", ".join(failures), pytrace=False)


def test_lockfile_sources():
    lock_path = ROOT / "uv.lock"
    assert lock_path.is_file()
    text = lock_path.read_text(encoding="utf-8")
    sources = re.findall(r"^source\s*=\s*(.+)$", text, flags=re.MULTILINE)
    assert sources, "uv.lock should declare package sources"
    allowed = {'{ editable = "." }', '{ registry = "https://pypi.org/simple" }'}
    bad = sorted(set(sources) - allowed)
    assert not bad, f"Unexpected uv.lock sources: {bad}"
    hosts = set(re.findall(r'https?://([^/\s"]+)', text))
    assert hosts <= {"pypi.org", "files.pythonhosted.org"}


def test_guard_patterns():
    for prefix in ("/Users" + "/", "/home" + "/", "C:" + "\\Users\\"):
        assert findings(prefix + "fixture-name/project") == {"local home"}
        assert not findings(prefix + "example/project")
    assert findings("Library/" + "CloudStorage/") == {"cloud path"}
    assert findings("-----BEGIN " + "OPENSSH PRIVATE KEY-----") == {"private key"}
    assert findings("sample" + "@" + "host.invalid") == {"email"}
    assert findings("192.168." + "1.2") == {"private IPv4"}
    assert findings("sk-" + "x" * 20) == {"token"}
    assert findings("CUSTOM", ("custom",)) == {"local denylist"}
    assert not findings("127.0.0.1 " + " ".join("test@" + d for d in PUBLIC_DOMAINS))
