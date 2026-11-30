"""Shared test setup. Every test runs offline and fast: no API keys or environment settings, no network
(HTTP, DNS or sockets), no long real sleeps, short SQLite lock waits, and a hard time limit per test."""

import faulthandler
import ipaddress
import json
import os
import socket
import sqlite3
import sys
import threading
import time
from pathlib import Path

import pytest
import requests

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

FIXTURES = ROOT / "tests" / "fixtures" / "visibility"
KEY_VARS = ("OPENAI_API_KEY", "ANTHROPIC_API_KEY", "GEMINI_API_KEY", "PERPLEXITY_API_KEY", "PAGESPEED_API_KEY")
# Settings the code reads from the environment: a developer's shell must not change what the tests do.
SETTING_VARS = (
    "AI_CHECKS_PER_IP_PER_DAY", "AI_CHECK_DAILY_LIMIT", "AI_CHECK_DAILY_USD", "AI_CHECK_ENGINES", "AI_CHECK_MODE",
    "AI_PLAN_DAILY_USD", "AI_PLAN_EFFORT", "AI_PLAN_MODE", "AI_STAGE_TIMEOUT_S", "API_DOCS", "API_TOKEN",
    "AUDITS_PER_IP_PER_HOUR", "AUDIT_MAX_ACTIVE", "AUDIT_MAX_ACTIVE_PER_IP", "AUDIT_MAX_PAGES", "AUDIT_TIMEOUT_S",
    "AUDIT_WORKERS", "CORS_ORIGINS", "DEMO_SITE", "GEO_WEB_DATA_DIR", "IP_HASH_SALT", "LEADS_PER_IP_PER_HOUR",
    "RESULT_TTL_DAYS", "RUN_PAGESPEED", "TRUST_PROXY")
TEST_TIMEOUT_S = float(os.environ.get("GEO_TEST_TIMEOUT_S") or 60)   # whole test incl. fixtures; 0 = off
MAX_REAL_SLEEP_S = 0.5      # polling sleeps (0.02 s) are fine; anything longer must be faked
SQLITE_TIMEOUT_S = 5.0      # production waits up to 30 s for a lock; in tests a stuck lock fails fast


# ------------------------------------------------------------------ DNS and socket guard
# Installed when this file is imported, before any test module, so code that keeps its own reference
# (web.urlcheck._getaddrinfo, urllib3 under web.safe_http) gets the guarded functions too. Loopback stays
# open: socket.socketpair() and asyncio's event loop use it on Windows. Tests that need DNS or a server
# fake them (fake_dns / fake_server in test_web.py). Attempts are recorded and fail the test.
NET_ATTEMPTS: list = []
_real_getaddrinfo = socket.getaddrinfo
_real_gethostbyname, _real_gethostbyname_ex = socket.gethostbyname, socket.gethostbyname_ex
_real_gethostbyaddr = socket.gethostbyaddr
_real_connect, _real_connect_ex = socket.socket.connect, socket.socket.connect_ex


def _host(host):
    return host.decode("ascii", "replace") if isinstance(host, bytes) else host


def _is_ip(host) -> bool:
    try:
        ipaddress.ip_address(str(host).split("%", 1)[0])
        return True
    except ValueError:
        return False


def _is_loopback(host) -> bool:
    if host == "localhost":
        return True
    try:
        return ipaddress.ip_address(str(host).split("%", 1)[0]).is_loopback
    except ValueError:
        return False


def _no_dns(host):
    NET_ATTEMPTS.append(("dns", host))
    return socket.gaierror(socket.EAI_NONAME, f"DNS lookup of {host!r} blocked in an offline test")


def _guarded_getaddrinfo(host, port, *args, **kwargs):
    h = _host(host)
    if h in (None, "") or _is_ip(h) or _is_loopback(h):     # answered without asking a DNS server
        return _real_getaddrinfo(host, port, *args, **kwargs)
    raise _no_dns(h)


def _guarded_gethostbyname(host):
    if _is_ip(host) or _is_loopback(host):
        return _real_gethostbyname(host)
    raise _no_dns(host)


def _guarded_gethostbyname_ex(host):
    if _is_ip(host) or _is_loopback(host):
        return _real_gethostbyname_ex(host)
    raise _no_dns(host)


def _guarded_gethostbyaddr(host):           # reverse DNS, also behind socket.getfqdn()
    if _is_loopback(host):
        return _real_gethostbyaddr(host)
    raise _no_dns(host)


def _check_address(address) -> None:
    if isinstance(address, tuple) and address and not _is_loopback(_host(address[0])):
        NET_ATTEMPTS.append(("connect", address[:2]))
        raise ConnectionRefusedError(f"connection to {address[:2]} blocked in an offline test")


def _guarded_connect(self, address):
    _check_address(address)
    return _real_connect(self, address)


def _guarded_connect_ex(self, address):
    _check_address(address)
    return _real_connect_ex(self, address)


# socket.create_connection (and urllib3's copy of it) resolves through socket.getaddrinfo and connects
# through socket.socket.connect, so it is covered by these.
socket.getaddrinfo = _guarded_getaddrinfo
socket.gethostbyname, socket.gethostbyname_ex = _guarded_gethostbyname, _guarded_gethostbyname_ex
socket.gethostbyaddr = _guarded_gethostbyaddr
socket.socket.connect, socket.socket.connect_ex = _guarded_connect, _guarded_connect_ex


# ------------------------------------------------------------------ sleeps and SQLite
LONG_SLEEPS: list = []
_real_sleep = time.sleep
_real_sqlite_connect = sqlite3.connect


def _guarded_sleep(seconds) -> None:
    """Short polling sleeps run; a long one is recorded (and cut short) so the test fails fast."""
    if seconds > MAX_REAL_SLEEP_S:
        LONG_SLEEPS.append(seconds)
        seconds = 0.01
    _real_sleep(seconds)


def _short_wait_connect(database, timeout=5.0, *args, **kwargs):
    """sqlite3.connect with the busy timeout capped at SQLITE_TIMEOUT_S."""
    return _real_sqlite_connect(database, min(float(timeout), SQLITE_TIMEOUT_S), *args, **kwargs)


@pytest.fixture(autouse=True)
def offline(monkeypatch):
    """Remove API keys and settings from the environment, block real HTTP calls, DNS and sockets, long
    real sleeps and long SQLite lock waits.

    Blocked calls are recorded and fail the test afterwards, because the code under test catches
    per-answer exceptions (a raise alone could be swallowed as a failed answer)."""
    for var in KEY_VARS + SETTING_VARS:
        monkeypatch.delenv(var, raising=False)
    attempts = []

    def blocked(*args, **kwargs):
        attempts.append(args[:1])
        raise RuntimeError("network access attempted in an offline test")

    for name in ("post", "get", "head", "request"):
        monkeypatch.setattr(requests, name, blocked)
    monkeypatch.setattr(time, "sleep", _guarded_sleep)
    monkeypatch.setattr(sqlite3, "connect", _short_wait_connect)
    NET_ATTEMPTS.clear()
    LONG_SLEEPS.clear()
    yield attempts
    assert not attempts, f"test tried to reach the network: {attempts}"
    assert not NET_ATTEMPTS, f"test tried to use real DNS or sockets (fake them): {NET_ATTEMPTS}"
    assert not LONG_SLEEPS, f"test slept for real (fake time.sleep or wait on an event): {LONG_SLEEPS} s"


@pytest.fixture
def load():
    """load(engine, name) -> a JSON response fixture from tests/fixtures/visibility/<engine>/<name>.json."""
    def _load(engine: str, name: str) -> dict:
        return json.loads((FIXTURES / engine / f"{name}.json").read_text(encoding="utf-8"))
    return _load


# ------------------------------------------------------------------ hang guard
@pytest.hookimpl(hookwrapper=True)
def pytest_runtest_protocol(item, nextitem):
    """A test (with its fixtures) running longer than TEST_TIMEOUT_S stops the run and prints every thread's
    stack, so the place it hangs is visible (what pytest-timeout's thread method does, without the package)."""
    timer = None
    if TEST_TIMEOUT_S > 0:
        timer = threading.Timer(TEST_TIMEOUT_S, _timed_out, args=(item,))
        timer.daemon = True
        timer.start()
    yield
    if timer is not None:
        timer.cancel()


def _timed_out(item) -> None:
    capman = item.config.pluginmanager.getplugin("capturemanager")
    if capman is not None:
        capman.suspend_global_capture(in_=True)
    sys.stderr.write(f"\n\n+++ Timeout: {item.nodeid} ran longer than {TEST_TIMEOUT_S:g} s. Stacks:\n")
    sys.stderr.flush()
    faulthandler.dump_traceback(file=sys.stderr, all_threads=True)
    sys.stderr.flush()
    os._exit(1)
