"""Offline tests for the website (web/): SSRF protection, URL handling, jobs, API flows, limits,
security headers, rendering and i18n. The audit engine is faked unless a test says otherwise;
the real engine runs against the bundled demo site (web/demo_site/) through DemoSession."""

from __future__ import annotations

import copy
import socket
import threading
import time
import types
import warnings

import pytest
import requests

warnings.filterwarnings("ignore", message=".*httpx.*")      # starlette prefers httpx2; httpx works
from fastapi.testclient import TestClient  # noqa: E402

from web import jobs as web_jobs  # noqa: E402
from web import safe_http, urlcheck  # noqa: E402
from web.app import create_app  # noqa: E402
from web.config import Settings, load_settings  # noqa: E402
from web.demo import DemoSession  # noqa: E402
from web.engine import Engine  # noqa: E402
from web.safe_http import BlockedRequest, SafeSession  # noqa: E402
from web.urlcheck import UnsafeURL, check_public, ip_is_blocked, normalize_url  # noqa: E402

PUBLIC_IP = "93.184.216.34"


# ------------------------------------------------------------------ helpers

def fake_dns(monkeypatch, table: dict):
    """Make the resolver answer from `table` (name -> ip or list of ips, or a callable)."""
    calls = []

    def resolver(host, port, family=0, type_=0, *a, **k):
        calls.append(host)
        ans = table.get(host)
        if callable(ans):
            ans = ans()
        if ans is None:
            raise socket.gaierror(f"unknown host {host}")
        ips = [ans] if isinstance(ans, str) else ans
        return [(socket.AF_INET6 if ":" in ip else socket.AF_INET, socket.SOCK_STREAM, 6, "", (ip, port))
                for ip in ips]

    monkeypatch.setattr(urlcheck, "_getaddrinfo", resolver)
    return calls


def fake_server(monkeypatch, responses: list[bytes]):
    """Replace the socket layer: each connection is served the next canned HTTP response."""
    connected = []

    def create_connection(address, timeout=None, source_address=None, socket_options=None):
        connected.append(address)
        ours, theirs = socket.socketpair()
        reply = responses.pop(0) if responses else b"HTTP/1.1 500 X\r\nContent-Length: 0\r\n\r\n"

        def serve():
            data = b""
            while b"\r\n\r\n" not in data:
                chunk = theirs.recv(4096)
                if not chunk:
                    break
                data += chunk
            theirs.sendall(reply)
            theirs.close()
        threading.Thread(target=serve, daemon=True).start()
        return ours

    monkeypatch.setattr(safe_http, "_create_connection", create_connection)
    return connected


def redirect_to(location: str) -> bytes:
    return (f"HTTP/1.1 302 Found\r\nLocation: {location}\r\nContent-Length: 0\r\n"
            "Connection: close\r\n\r\n").encode()


OK_PAGE = (b"HTTP/1.1 200 OK\r\nContent-Type: text/html\r\nContent-Length: 13\r\nConnection: close\r\n\r\n"
           b"<p>hello</p>\n")


# ------------------------------------------------------- URL rules (static)

@pytest.mark.parametrize("raw, expected", [
    ("example.co.il", "https://example.co.il/"),
    ("  WWW.Example.com/Path?q=1#frag ", "https://www.example.com/Path?q=1"),
    ("http://example.com:80/", "http://example.com/"),
    ("https://example.com:443", "https://example.com/"),
    ("example.com:443/about", "https://example.com/about"),
    ("https://קלסריקה.co.il/", "https://xn--8dbjiu2adf.co.il/"),
    ("HTTPS://SHOP.EXAMPLE.COM./", "https://shop.example.com/"),
])
def test_normalize_url(raw, expected):
    assert normalize_url(raw) == expected


@pytest.mark.parametrize("raw, code", [
    ("", "empty"),
    ("http://127.0.0.1/", "ip_literal"),
    ("http://10.0.0.1/", "ip_literal"),
    ("192.168.1.10", "ip_literal"),
    ("http://169.254.169.254/latest/meta-data/", "ip_literal"),
    ("http://[::1]/", "ip_literal"),
    ("http://[::ffff:127.0.0.1]/", "ip_literal"),
    ("http://2130706433/", "ip_literal"),
    ("http://0x7f000001/", "ip_literal"),
    ("http://127.1/", "ip_literal"),
    ("http://localhost/", "local"),
    ("localhost", "local"),
    ("http://admin.localhost/", "local"),
    ("http://metadata.google.internal/computeMetadata/v1/", "local"),
    ("http://printer.local/", "local"),
    ("http://intranet/", "invalid"),
    ("ftp://example.com/", "scheme"),
    ("file:///etc/passwd", "scheme"),
    ("javascript:alert(1)", "scheme"),
    ("gopher://example.com:70/", "scheme"),
    ("https://example.com:8443/", "port"),
    ("http://example.com:22/", "port"),
    ("http://user:pass@example.com/", "userinfo"),
    ("http://example.com@evil.com/", "userinfo"),
    ("http://exa mple.com/", "invalid"),
    ("http://example.com\\@127.0.0.1/", "invalid"),
])
def test_unsafe_urls_are_refused(raw, code):
    with pytest.raises(UnsafeURL) as exc:
        normalize_url(raw)
    assert exc.value.code == code


@pytest.mark.parametrize("ip, blocked", [
    ("127.0.0.1", True), ("10.1.2.3", True), ("172.16.5.4", True), ("192.168.0.1", True),
    ("169.254.169.254", True), ("100.64.0.1", True), ("0.0.0.0", True), ("224.0.0.1", True),
    ("255.255.255.255", True), ("240.0.0.1", True), ("100.100.100.200", True),
    ("::1", True), ("::", True), ("fe80::1", True), ("fc00::1", True), ("fd00:ec2::254", True),
    ("ff02::1", True), ("::ffff:10.0.0.1", True), ("64:ff9b::a00:1", True), ("2002:a00:1::1", True),
    ("2001:db8::1", True), ("fe80::1%12", True), ("not-an-ip", True),
    (PUBLIC_IP, False), ("8.8.8.8", False), ("2606:4700:4700::1111", False), ("::ffff:8.8.8.8", False),
])
def test_ip_classification(ip, blocked):
    assert ip_is_blocked(ip) is blocked


def test_dns_name_resolving_to_private_ip_is_refused(monkeypatch):
    fake_dns(monkeypatch, {"sneaky.example.com": "10.0.0.5", "mixed.example.com": [PUBLIC_IP, "127.0.0.1"],
                           "v6.example.com": "::1", "ok.example.com": PUBLIC_IP})
    for host in ("sneaky", "mixed", "v6"):
        with pytest.raises(UnsafeURL) as exc:
            check_public(f"https://{host}.example.com/")
        assert exc.value.code == "private"
    assert check_public("https://ok.example.com/") == [(socket.AF_INET, PUBLIC_IP)]
    with pytest.raises(UnsafeURL) as exc:
        check_public("https://missing.example.com/")
    assert exc.value.code == "dns"


# ------------------------------------------- enforcement in the HTTP session

def test_session_refuses_private_dns_at_connect_time(monkeypatch):
    fake_dns(monkeypatch, {"rebind.example.com": "192.168.1.1"})
    connected = fake_server(monkeypatch, [OK_PAGE])
    s = SafeSession()
    with pytest.raises(BlockedRequest) as exc:
        s.get("http://rebind.example.com/")
    assert exc.value.code == "private" and connected == []
    assert s.blocked and s.blocked[0][1] == "private"


def test_dns_rebinding_is_caught_at_connect_time(monkeypatch):
    answers = iter([PUBLIC_IP, "127.0.0.1"])
    fake_dns(monkeypatch, {"rebind.example.com": lambda: next(answers)})
    connected = fake_server(monkeypatch, [OK_PAGE])
    check_public("http://rebind.example.com/")            # the pre-check sees a public answer ...
    with pytest.raises(BlockedRequest):                    # ... the connect sees the private one
        SafeSession().get("http://rebind.example.com/")
    assert connected == []


def test_session_connects_to_the_checked_ip(monkeypatch):
    fake_dns(monkeypatch, {"public.example.com": PUBLIC_IP})
    connected = fake_server(monkeypatch, [OK_PAGE])
    r = SafeSession().get("http://public.example.com/")
    assert r.status_code == 200 and b"hello" in r.content
    assert connected == [(PUBLIC_IP, 80)]


@pytest.mark.parametrize("location, code", [
    ("http://internal.example.com/admin", "private"),
    ("http://127.0.0.1/", "ip_literal"),
    ("http://[::1]/", "ip_literal"),
    ("http://169.254.169.254/latest/meta-data/", "ip_literal"),
    ("http://public.example.com:8080/", "port"),
    ("http://localhost/", "local"),
])
def test_redirect_hops_are_checked(monkeypatch, location, code):
    fake_dns(monkeypatch, {"public.example.com": PUBLIC_IP, "internal.example.com": "10.0.0.7"})
    connected = fake_server(monkeypatch, [redirect_to(location), OK_PAGE])
    s = SafeSession()
    with pytest.raises(BlockedRequest) as exc:
        s.get("http://public.example.com/")
    assert exc.value.code == code
    assert connected == [(PUBLIC_IP, 80)]                  # only the first, public hop was contacted


def test_redirect_to_a_bad_scheme_is_refused(monkeypatch):
    fake_dns(monkeypatch, {"public.example.com": PUBLIC_IP})
    fake_server(monkeypatch, [redirect_to("file:///etc/passwd")])
    with pytest.raises(requests.exceptions.RequestException):
        SafeSession().get("http://public.example.com/")


def test_session_ignores_proxies_and_honours_deadline(monkeypatch):
    monkeypatch.setenv("HTTP_PROXY", "http://10.0.0.1:3128")
    fake_dns(monkeypatch, {"public.example.com": PUBLIC_IP})
    connected = fake_server(monkeypatch, [OK_PAGE])
    SafeSession().get("http://public.example.com/")
    assert connected == [(PUBLIC_IP, 80)]                  # straight to the site, not the proxy
    with pytest.raises(requests.exceptions.Timeout):
        SafeSession(deadline=time.monotonic() - 1).get("http://public.example.com/")
    s = SafeSession(max_requests=1)
    fake_server(monkeypatch, [OK_PAGE, OK_PAGE])
    s.get("http://public.example.com/")
    with pytest.raises(BlockedRequest):
        s.get("http://public.example.com/")


# ------------------------------------------------------------ app fixtures

def sample_result(**over) -> dict:
    geo_checks = [
        {"id": "crawlers", "status": "warn", "title": "AI and search tools are allowed to read your site", "weight": 10,
         "found": "PerplexityBot is blocked.", "why": "Blocked tools can't read you.", "fix": "Allow it.",
         "snippet": "User-agent: PerplexityBot\nAllow: /"},
        {"id": "schema", "status": "fail", "title": "Business details labeled", "weight": 8, "found": "None.",
         "why": "Machines read it.", "fix": "Add JSON-LD.", "snippet": ""},
        {"id": "phone", "status": "pass", "title": "Phone", "weight": 7, "found": "09-765-4321", "why": "", "fix": ""},
        {"id": "meta", "status": "pass", "title": "Title", "weight": 5, "found": "Title ok", "why": "", "fix": ""},
    ]
    r = {"version": 1, "requested_url": "https://shop.example.com/", "url": "https://shop.example.com/",
         "domain": "shop.example.com", "scanned_at": "2026-11-26", "site_lang": "he",
         "business": {"name": "Example Shop", "domain": "shop.example.com", "aliases": [], "category": "",
                      "city": "", "profile": ""},
         "geo": {"score": 55, "checks": geo_checks, "fixes": [], "has_fixes": False, "problem": None, "notes": []},
         "seo": {"available": False}, "pagespeed": {"available": False, "data": None},
         "modules": {"geo": True, "seo": False, "pagespeed": False, "ai": True, "fixes": False}, "blocked": False}
    r.update(over)
    return r


class FakeEngine:
    """Stands in for web.engine.Engine: no crawling, canned results, records calls."""

    def __init__(self, result=None, *, ai=True, ai_result=None, fail=False, gate: threading.Event | None = None,
                 ai_module=None):
        self.result = result or sample_result()
        self.ai, self.fail, self.gate = ai, fail, gate
        self.ai_result = ai_result or {"ok": True, "refused": None, "demo": True, "lang": "he",
                                       "overall": {"mention_rate": 0.25, "verdict": "sometimes",
                                                   "verdict_text": "Sometimes."},
                                       "per_engine": {"gemini": {"label": "Gemini", "asked": 4, "mentioned_count": 1}},
                                       "competitors_named": [{"name": "Rival Ltd", "count": 2}],
                                       "sources": [{"domain": "shop.example.com", "count": 1, "own": True}],
                                       "insights": ["One insight."], "cost_estimate_usd": 0.0}
        self.ai_module = ai_module
        self.audit_calls, self.ai_calls = [], []

    def module(self, name):
        return self.ai_module if name == "geo_ai_light" else None

    def capabilities(self):
        return {"geo": True, "seo": False, "pagespeed": False, "ai": self.ai}

    def run_audit(self, url, *, session, pagespeed_session=None, progress=lambda *a: None, pool=None):
        self.audit_calls.append((url, session))
        progress("fetch", "active")
        if self.gate is not None:
            self.gate.wait(10)
        if self.fail:
            raise RuntimeError("engine exploded")
        progress("fetch", "done")
        progress("speed", "skipped")
        return self.result

    def run_ai_check(self, result, *, email, lang, budget=None):
        self.ai_calls.append((email, lang, budget))
        return self.ai_result


def make_client(tmp_path, engine=None, **settings_kw) -> tuple[TestClient, object]:
    kw = {"data_dir": tmp_path, "run_pagespeed": False, **settings_kw}
    app = create_app(Settings(**kw), engine=engine or FakeEngine(),
                     session_factory=lambda deadline: DemoSession(deadline=deadline))
    return TestClient(app), app.state.ctx


def wait_job(client, job_id: str, timeout: float = 10) -> dict:
    end = time.monotonic() + timeout
    while time.monotonic() < end:
        st = client.get(f"/api/audit/{job_id}").json()
        if st["status"] in ("done", "error"):
            return st
        time.sleep(0.02)
    raise AssertionError("job didn't finish")


def wait_ai(client, job_id: str, timeout: float = 10) -> dict:
    end = time.monotonic() + timeout
    while time.monotonic() < end:
        st = client.get(f"/api/ai-check/{job_id}").json()
        if st["status"] != "running":
            return st
        time.sleep(0.02)
    raise AssertionError("AI check didn't finish")


def start(client, url="shop.example.com", lang="he", **extra) -> str:
    r = client.post("/api/audit", json={"url": url, "lang": lang, **extra}, headers=extra.pop("headers", None))
    assert r.status_code == 200, r.text
    return r.json()["job_id"]


# ---------------------------------------------------------------- job lifecycle

def test_job_lifecycle_with_fake_engine(tmp_path):
    engine = FakeEngine()
    client, ctx = make_client(tmp_path, engine=engine, demo_site=True)
    r = client.post("/api/audit", json={"url": "Shop.Example.com", "lang": "en"})
    body = r.json()
    assert r.status_code == 200 and body["report_url"] == f"/en/r/{body['job_id']}"
    st = wait_job(client, body["job_id"])
    assert st["status"] == "done" and st["result"]["domain"] == "shop.example.com"
    steps = {s["id"]: s["state"] for s in st["steps"]}
    assert steps["fetch"] == "done" and steps["speed"] == "skipped"
    assert all(s["label"] for s in st["steps"])
    assert engine.audit_calls[0][0] == "https://shop.example.com/"
    assert (tmp_path / "app.db").exists()


def test_job_error_and_timeout(tmp_path, monkeypatch):
    client, _ = make_client(tmp_path, engine=FakeEngine(fail=True), demo_site=True)
    st = wait_job(client, start(client))
    assert st["status"] == "error" and st["error"] == "failed" and st["message"]

    gate = threading.Event()
    monkeypatch.setattr(web_jobs, "GRACE_S", 0)
    client, ctx = make_client(tmp_path / "t", engine=FakeEngine(gate=gate), demo_site=True, job_timeout_s=1)
    job_id = start(client)
    ctx.jobs.deadlines[job_id] -= 2                         # the time limit has passed, without waiting for it
    st = client.get(f"/api/audit/{job_id}", params={"lang": "en"}).json()
    assert st["status"] == "error" and st["error"] == "timeout" and "too long" in st["message"]
    gate.set()                                              # the late result must not overwrite the timeout
    end = time.monotonic() + 5
    while ctx.jobs.gate.active() and time.monotonic() < end:  # the job thread has handled its late result
        time.sleep(0.01)
    assert ctx.jobs.gate.active() == 0
    assert client.get(f"/api/audit/{job_id}").json()["status"] == "error"


def test_unknown_job_is_404(tmp_path):
    client, _ = make_client(tmp_path)
    assert client.get("/api/audit/doesnotexist123").status_code == 404
    assert client.get("/api/audit/bad id!").status_code == 404


def test_api_refuses_private_targets_before_creating_a_job(tmp_path, monkeypatch):
    fake_dns(monkeypatch, {"sneaky.example.com": "10.0.0.5"})
    engine = FakeEngine()
    client, ctx = make_client(tmp_path, engine=engine)           # demo_site off: real DNS rules apply
    for url, code in [("sneaky.example.com", "private"), ("http://127.0.0.1/", "ip_literal"),
                      ("localhost:8000", "port"), ("http://[::1]/", "ip_literal"),
                      ("http://169.254.169.254/", "ip_literal"), ("ftp://example.com", "scheme"),
                      ("nope.invalid-tld-zzz.example", "dns")]:
        r = client.post("/api/audit", json={"url": url, "lang": "en"})
        assert r.status_code == 400 and r.json()["error"] == code, (url, r.text)
        assert r.json()["message"]
    assert engine.audit_calls == []


# ------------------------------------------------------------- abuse limits

def test_audit_rate_limit_per_ip(tmp_path):
    client, _ = make_client(tmp_path, demo_site=True, audits_per_ip_per_hour=2)
    start(client)
    start(client)
    r = client.post("/api/audit", json={"url": "shop.example.com", "lang": "en"})
    assert r.status_code == 429 and r.json()["error"] == "rate_limited"
    assert int(r.headers["Retry-After"]) > 0 and "minutes" in r.json()["message"]


def test_concurrency_caps(tmp_path):
    gate = threading.Event()
    client, ctx = make_client(tmp_path, engine=FakeEngine(gate=gate), demo_site=True, trust_proxy=True,
                              max_active_per_ip=2, max_active_jobs=3)
    a = {"X-Forwarded-For": "203.0.113.1"}
    for _ in range(2):
        assert client.post("/api/audit", json={"url": "a.example.com"}, headers=a).status_code == 200
    r = client.post("/api/audit", json={"url": "a.example.com"}, headers=a)
    assert r.status_code == 429 and r.json()["error"] == "ip_busy"
    assert client.post("/api/audit", json={"url": "b.example.com"},
                       headers={"X-Forwarded-For": "203.0.113.2"}).status_code == 200
    r = client.post("/api/audit", json={"url": "c.example.com"}, headers={"X-Forwarded-For": "203.0.113.3"})
    assert r.status_code == 503 and r.json()["error"] == "server_busy"
    gate.set()
    end = time.monotonic() + 5
    while ctx.jobs.gate.active() and time.monotonic() < end:
        time.sleep(0.02)
    assert ctx.jobs.gate.active() == 0                       # slots are released when jobs end


def test_security_headers_everywhere(tmp_path):
    client, _ = make_client(tmp_path)
    for path in ("/healthz", "/api/audit/doesnotexist123", "/static/app.css", "/", "/static/nope.css"):
        h = client.get(path).headers
        csp = h["Content-Security-Policy"]
        assert "script-src 'self'" in csp and "default-src 'none'" in csp and "unsafe-inline" not in csp
        assert h["X-Content-Type-Options"] == "nosniff" and h["X-Frame-Options"] == "DENY"
    assert client.get("/api/audit/doesnotexist123").headers["Cache-Control"] == "no-store"
    assert client.get("/docs").status_code == 404                # no CDN-based docs page


def test_post_requires_json_and_same_origin(tmp_path):
    client, _ = make_client(tmp_path, demo_site=True)
    r = client.post("/api/audit", content="url=shop.example.com", headers={"Content-Type": "text/plain"})
    assert r.status_code == 415
    r = client.post("/api/audit", json={"url": "shop.example.com"}, headers={"Origin": "https://evil.example"})
    assert r.status_code == 403
    r = client.post("/api/audit", json={"url": "shop.example.com"}, headers={"Origin": "http://testserver"})
    assert r.status_code == 200
    r = client.post("/api/audit", content=b"x" * 20000, headers={"Content-Type": "application/json"})
    assert r.status_code == 413
    r = client.post("/api/audit", json={"url": "shop.example.com", "website": "http://spam"})
    assert r.status_code == 400                                  # honeypot filled in


# ------------------------------------------------------------ light AI check

def finished_job(client) -> str:
    job_id = start(client)
    assert wait_job(client, job_id)["status"] == "done"
    return job_id


def test_ai_check_validation_and_demo_flow(tmp_path):
    engine = FakeEngine()
    client, ctx = make_client(tmp_path, engine=engine, demo_site=True)
    job_id = finished_job(client)

    def post(**kw):
        return client.post("/api/ai-check", json={"job_id": job_id, "lang": "en", **kw})

    r = post(email="not-an-email", consent=True)
    assert r.status_code == 400 and r.json()["error"] == "email"
    for consent in (None, False, "no"):
        r = post(email="owner@shop.example.com", consent=consent)
        assert r.status_code == 400 and r.json()["error"] == "consent"
    assert client.post("/api/ai-check", json={"job_id": "doesnotexist123", "email": "a@b.co",
                                              "consent": True}).status_code == 404
    r = post(email="Owner@Shop.Example.com", consent=True)
    assert r.status_code == 200 and r.json()["status"] == "running" and r.json()["demo"] is True
    st = wait_ai(client, job_id)
    assert st["status"] == "done" and st["demo"] is True
    assert engine.ai_calls == [("Owner@shop.example.com", "en", None)]     # demo: no budget
    leads = ctx.store.leads("ai_check")
    assert len(leads) == 1 and leads[0]["consent"] == 1 and leads[0]["job_id"] == job_id
    assert post(email="other@shop.example.com", consent=True).json()["status"] == "done"
    assert len(engine.ai_calls) == 1                              # one AI check per report


def test_ai_check_needs_a_finished_report(tmp_path):
    gate = threading.Event()
    client, _ = make_client(tmp_path, engine=FakeEngine(gate=gate), demo_site=True)
    job_id = start(client)
    r = client.post("/api/ai-check", json={"job_id": job_id, "email": "a@b.co", "consent": True})
    assert r.status_code == 409
    gate.set()


def test_ai_check_budget_refusal(tmp_path):
    class RefusingBudget:
        def __init__(self, db_path, *, daily_limit=None, daily_usd=None):
            self.db_path = db_path

        def would_allow(self, domain, email, cost_usd=0.0):
            return "daily_limit", 3600

    ai_mod = types.SimpleNamespace(Budget=RefusingBudget, run_light_check=lambda *a, **k: {})
    engine = FakeEngine(ai_module=ai_mod)
    client, ctx = make_client(tmp_path, engine=engine, demo_site=True, ai_mode="live", ai_keys={"gemini": "k"})
    job_id = finished_job(client)
    r = client.post("/api/ai-check", json={"job_id": job_id, "email": "a@b.co", "consent": True, "lang": "en"})
    assert r.json()["status"] == "refused" and "today's limit" in r.json()["message"]
    assert engine.ai_calls == [] and len(ctx.store.leads("ai_check")) == 1   # the lead is still kept
    assert client.get(f"/api/ai-check/{job_id}").json()["status"] == "refused"


def test_ai_check_refusal_returned_by_the_module(tmp_path):
    engine = FakeEngine(ai_result={"ok": False, "refused": "email_recent", "reason": "x", "demo": False})
    client, _ = make_client(tmp_path, engine=engine, demo_site=True)
    job_id = finished_job(client)
    client.post("/api/ai-check", json={"job_id": job_id, "email": "a@b.co", "consent": True, "lang": "en"})
    assert wait_ai(client, job_id)["status"] == "refused"
    msg = client.get(f"/api/ai-check/{job_id}", params={"lang": "en"}).json()["message"]
    assert "24 hours" in msg


def test_ai_check_rate_limit(tmp_path):
    client, _ = make_client(tmp_path, demo_site=True, ai_checks_per_ip_per_day=1)
    jobs = [finished_job(client) for _ in range(2)]
    assert client.post("/api/ai-check", json={"job_id": jobs[0], "email": "a@b.co",
                                              "consent": True}).status_code == 200
    r = client.post("/api/ai-check", json={"job_id": jobs[1], "email": "a@b.co", "consent": True})
    assert r.status_code == 429 and r.json()["error"] == "rate_limited"


# ----------------------------------------------------------------- contact

def test_contact_lead(tmp_path):
    client, ctx = make_client(tmp_path, demo_site=True, leads_per_ip_per_hour=3)
    job_id = finished_job(client)
    no_consent = client.post("/api/contact", json={"job_id": job_id, "email": "dana@example.co.il"})
    assert no_consent.status_code == 400 and no_consent.json()["error"] == "consent"
    r = client.post("/api/contact", json={"job_id": job_id, "email": "dana@example.co.il", "name": " Dana‮ ",
                                          "phone": "052-123-4567", "message": "Please call", "lang": "he",
                                          "consent": True})
    assert r.status_code == 200 and r.json()["ok"] is True and r.json()["message"]
    lead = ctx.store.leads("contact")[0]
    assert (lead["email"], lead["name"], lead["phone"], lead["job_id"]) == \
        ("dana@example.co.il", "Dana", "052-123-4567", job_id)
    assert lead["url"] == "https://shop.example.com/" and len(lead["ip_hash"]) == 32
    assert client.post("/api/contact", json={"email": "nope"}).status_code == 400
    assert client.post("/api/contact", json={"email": "a@b.co", "phone": "call me", "consent": True}).json()["error"] == "phone"
    r = client.post("/api/contact", json={"email": "bot@b.co", "website": "spam.example"})
    assert r.status_code == 200 and len(ctx.store.leads("contact")) == 1   # honeypot: looks fine, not stored
    client.post("/api/contact", json={"email": "b@b.co", "consent": True})
    assert client.post("/api/contact", json={"email": "c@b.co", "consent": True}).status_code == 200
    assert client.post("/api/contact", json={"email": "d@b.co", "consent": True}).status_code == 429


# ------------------------------------------- real engine, optional modules

def demo_settings(tmp_path, **kw) -> Settings:
    return Settings(data_dir=tmp_path, demo_site=True, **kw)


def run_real(engine: Engine) -> dict:
    from concurrent.futures import ThreadPoolExecutor
    steps = []
    with ThreadPoolExecutor(2) as pool:
        out = engine.run_audit("https://demo-bakery.co.il/", session=DemoSession(), pagespeed_session=DemoSession(),
                               progress=lambda s, st: steps.append((s, st)), pool=pool)
    out["_steps"] = steps
    return out


def test_real_engine_without_seo_and_ai_modules(tmp_path):
    engine = Engine(demo_settings(tmp_path), seo_mod=None, ai_mod=None)
    assert engine.capabilities() == {"geo": True, "seo": False, "pagespeed": False, "ai": False}
    out = run_real(engine)
    assert out["seo"] == {"available": False} and out["pagespeed"]["available"] is False
    assert isinstance(out["geo"]["score"], int) and out["geo"]["checks"]
    assert out["business"]["name"] and out["domain"] == "demo-bakery.co.il" and out["site_lang"] == "he"
    assert ("speed", "skipped") in out["_steps"] and ("fetch", "done") in out["_steps"]
    with pytest.raises(Exception):
        engine.run_ai_check(out, email="a@b.co", lang="he")
    assert Engine(demo_settings(tmp_path)).module("geo_module_that_does_not_exist") is None


def test_real_engine_crawls_once_and_feeds_seo_the_snapshot(tmp_path):
    seen = {}

    def seo_from_snapshot(snapshot, *, pagespeed=None, lang="he"):
        seen.setdefault("snapshots", []).append(snapshot)
        seen["pagespeed"] = pagespeed
        return {"score": 71 if lang == "he" else 72, "checks": [
            {"id": "title", "status": "pass", "title": f"title-{lang}", "detail": "ok", "fix": "", "weight": 3}]}

    def fetch_pagespeed(url, *, strategy="mobile", key=None, session=None):
        r = session.get("https://www.googleapis.com/pagespeedonline/v5/runPagespeed", params={"url": url})
        return {"performance": r.json()["lighthouseResult"]["categories"]["performance"]["score"]}

    seo = types.SimpleNamespace(seo_from_snapshot=seo_from_snapshot, fetch_pagespeed=fetch_pagespeed)
    session = DemoSession()
    engine = Engine(demo_settings(tmp_path), seo_mod=seo, ai_mod=None)
    from concurrent.futures import ThreadPoolExecutor
    with ThreadPoolExecutor(2) as pool:
        out = engine.run_audit("https://demo-bakery.co.il/", session=session, pagespeed_session=DemoSession(),
                               pool=pool)
    assert out["modules"]["seo"] and out["modules"]["pagespeed"]
    assert out["seo"]["by_lang"]["he"]["score"] == 71 and out["seo"]["by_lang"]["en"]["score"] == 72
    assert out["pagespeed"]["data"] == {"performance": 0.62} == seen["pagespeed"]
    assert seen["snapshots"][0] is seen["snapshots"][1]
    homepage_visits = [u for u in session.calls if u == "https://demo-bakery.co.il/"]
    assert len(homepage_visits) == 4             # normal visit + 3 simulated AI crawlers, each once


def test_real_engine_audits_the_snapshot_without_replaying_the_crawl(tmp_path, monkeypatch):
    import geo_audit
    parsed = []
    real_parse = geo_audit.parse_page

    def counting_parse(url, *a, **k):
        parsed.append(url)
        return real_parse(url, *a, **k)

    def no_second_audit(*a, **k):
        raise AssertionError("audit() replays the crawl; the engine should use audit_from_snapshot")

    monkeypatch.setattr(geo_audit, "parse_page", counting_parse)
    monkeypatch.setattr(geo_audit, "audit", no_second_audit)
    out = run_real(Engine(demo_settings(tmp_path), seo_mod=None, ai_mod=None))
    assert out["geo"]["score"] is not None and out["geo"]["fixes"]
    home = "https://demo-bakery.co.il/"
    assert parsed.count(home) <= 4              # normal visit + 3 simulated crawlers, each parsed once
    assert all(parsed.count(u) == 1 for u in set(parsed) - {home}), parsed


def test_real_engine_passes_business_facts_to_the_ai_check(tmp_path):
    out = run_real(Engine(demo_settings(tmp_path), seo_mod=None, ai_mod=None))
    b = out["business"]
    assert (b["name"], b["category_he"], b["category_en"], b["city"]) == ("מאפיית השקד", "מאפייה", "bakery", "רעננה")
    assert b["profile"] == "restaurant" and b["country"] == "IL" and b["phone"]
    seen = {}
    real = __import__("geo_ai_light")

    def spy(business, **kw):
        seen.update(business)
        return real.run_light_check(business, **kw)

    engine = Engine(demo_settings(tmp_path), seo_mod=None, ai_mod=types.SimpleNamespace(run_light_check=spy))
    res = engine.run_ai_check(out, email="owner@example.co.il", lang="he")
    assert seen["category_he"] == "מאפייה" and seen["city"] == "רעננה" and seen["email"] == "owner@example.co.il"
    assert res["demo"] and res["overall"]["verdict"] != "no_category"
    assert sum(q["type"] == "discovery" for q in res["questions"]) == 3


def test_broken_seo_module_does_not_sink_the_report(tmp_path):
    def boom(*a, **k):
        raise ValueError("half-written module")
    engine = Engine(demo_settings(tmp_path), seo_mod=types.SimpleNamespace(seo_from_snapshot=boom), ai_mod=None)
    out = run_real(engine)
    assert out["seo"] == {"available": True, "error": "ValueError"} and out["geo"]["score"] is not None


def test_seo_audit_fallback_uses_the_recorded_crawl(tmp_path):
    calls = []

    def seo_audit(url, *, session=None, max_pages=5, run_pagespeed=True, pagespeed_key=None):
        calls.append(run_pagespeed)
        r = session.get(url, headers={"User-Agent": "SEO-bot"})
        return {"score": 50 if r.status_code == 200 else 0, "checks": []}

    session = DemoSession()
    engine = Engine(demo_settings(tmp_path, run_pagespeed=False), seo_mod=types.SimpleNamespace(seo_audit=seo_audit),
                    ai_mod=None)
    from concurrent.futures import ThreadPoolExecutor
    with ThreadPoolExecutor(1) as pool:
        out = engine.run_audit("https://demo-bakery.co.il/", session=session, pool=pool)
    assert out["seo"]["by_lang"]["he"]["score"] == 50 and calls == [False]
    assert len([u for u in session.calls if u == "https://demo-bakery.co.il/"]) == 4   # served from memory


def test_ai_check_with_missing_module_still_keeps_the_lead(tmp_path):
    client, ctx = make_client(tmp_path, engine=FakeEngine(ai=False), demo_site=True)
    job_id = finished_job(client)
    r = client.post("/api/ai-check", json={"job_id": job_id, "email": "a@b.co", "consent": True, "lang": "en"})
    assert r.json()["status"] == "unavailable" and "coming soon" in r.json()["message"]
    assert len(ctx.store.leads("ai_check")) == 1


def test_default_settings_never_spend_money(tmp_path, monkeypatch):
    """Keys in the environment are ignored unless AI_CHECK_MODE=live is set explicitly."""
    for var in ("GEMINI_API_KEY", "PERPLEXITY_API_KEY", "OPENAI_API_KEY"):
        monkeypatch.setenv(var, "sk-fake-not-a-real-key")
    monkeypatch.delenv("AI_CHECK_MODE", raising=False)
    s = load_settings()
    assert s.ai_mode == "demo" and s.ai_keys == {} and s.ai_live is False
    monkeypatch.setenv("AI_CHECK_MODE", "live")
    assert load_settings().ai_live is True

    import geo_ai_light
    import geo_visibility
    captured = {}
    real = geo_ai_light.run_light_check

    def spy(business, **kw):
        captured.update(kw)
        return real(business, **kw)

    def no_paid_calls(*a, **k):
        raise AssertionError("a paid API call was attempted")

    monkeypatch.setattr(geo_ai_light, "run_light_check", spy)
    monkeypatch.setattr(geo_visibility, "live_ask", no_paid_calls)
    s.data_dir = tmp_path
    engine = Engine(s)
    result = sample_result(business={"name": "מאפיית השקד", "domain": "demo-bakery.co.il", "aliases": [],
                                     "category": "מאפייה", "city": "רעננה", "profile": "restaurant"},
                           domain="demo-bakery.co.il")
    out = engine.run_ai_check(result, email="owner@example.co.il", lang="he")
    assert captured["keys"] == {} and captured["demo"] is True and captured["budget"] is None
    assert out["demo"] is True and out["ok"] is True and out["overall"]["verdict"]


# ------------------------------------------------------------------- pages

import json  # noqa: E402
from markupsafe import escape as html_escape  # noqa: E402  (same escaping as Jinja)
import re  # noqa: E402

from web import i18n, i18n_checks  # noqa: E402

EVIL = '<script>alert(1)</script>'
EVIL_ATTR = '"><img src=x onerror=alert(2)>'


def assert_csp_clean(html: str) -> None:
    """No inline executable scripts, no external assets."""
    for tag in re.findall(r"<script\b[^>]*>", html):
        assert 'src="/static/' in tag or 'type="application/json"' in tag, tag
    assert not re.search(r'(?:src|href)="(?:https?:)?//(?!testserver)', re.sub(r'class="site-link"[^>]*>', "", html)
                         .replace('href="https://shop.example.com/"', "")), "external asset"
    assert " style=" not in html and " on" + "click=" not in html


def report_client(tmp_path, result=None, **kw):
    client, ctx = make_client(tmp_path, engine=FakeEngine(result=result or sample_result()), demo_site=True, **kw)
    job_id = finished_job(client)
    return client, ctx, job_id


def test_landing_pages_in_both_languages(tmp_path):
    client, _ = make_client(tmp_path)
    he, en = client.get("/"), client.get("/en")
    assert he.status_code == en.status_code == 200
    assert '<html lang="he" dir="rtl">' in he.text and '<html lang="en" dir="ltr">' in en.text
    assert "בדקו איך העסק שלכם נראה בגוגל ובצ'אטבוטים של AI" in he.text.replace("&#39;", "'")
    assert "See how your business looks on Google" in en.text
    assert 'href="/en"' in he.text and 'href="/"' in en.text
    for page in (he, en):
        assert_csp_clean(page.text)
        assert "default-src 'none'" in page.headers["Content-Security-Policy"]
        assert 'name="website"' in page.text and 'for="url"' in page.text
    strings = json.loads(re.search(r'<script type="application/json" id="strings">(.*?)</script>', en.text).group(1))
    assert strings["copied"] == "Copied!"
    assert client.get("/static/app.js").status_code == 200 and client.get("/static/app.css").status_code == 200


def test_report_escapes_hostile_site_text(tmp_path):
    hostile = sample_result(url="javascript:alert(3)", domain="shop.example.com")
    hostile["business"]["name"] = EVIL
    hostile["geo"]["checks"][0].update(title=EVIL, found=EVIL_ATTR, snippet="</code></pre>" + EVIL)
    hostile["geo"]["checks"][1]["found"] = EVIL
    hostile["geo"]["problem"] = {"kind": "blocked", "message": EVIL}
    hostile["geo"]["notes"] = [EVIL_ATTR]
    hostile["geo"]["has_fixes"] = True
    hostile["geo"]["fixes"] = [{"id": "x", "title": EVIL, "why": EVIL_ATTR, "how": "h", "effort": "easy", "impact": 7,
                                "status": "fail", "snippet": EVIL, "snippet_type": "json-ld", "where_to_put": EVIL,
                                "he": {"title": EVIL, "why": EVIL_ATTR, "how": "h"}}]
    client, _, job_id = report_client(tmp_path, hostile)
    for path in (f"/r/{job_id}", f"/en/r/{job_id}"):
        html = client.get(path).text
        assert "<script>alert" not in html and "<img src=x" not in html and "</code></pre><script" not in html
        assert "&lt;script&gt;alert(1)&lt;/script&gt;" in html
        assert 'href="javascript:' not in html
        assert_csp_clean(html)


def test_placeholder_report_shows_why_there_is_no_score(tmp_path):
    """Live: pacificcrest's 'Launching Soon' page showed GEO 41 / SEO 61; now both are null and say why."""
    r = sample_result()
    r["geo"].update(score=None, problem={"kind": "placeholder", "message": "Your homepage is a placeholder page.",
                                         "message_he": "דף הבית שלכם הוא דף זמני."})
    r["seo"] = copy.deepcopy(SEO_RESULT)
    for part in r["seo"]["by_lang"].values():
        part["score"] = None
    r["modules"].update(seo=True)
    client, _, job_id = report_client(tmp_path, r)
    he, en = client.get(f"/r/{job_id}").text, client.get(f"/en/r/{job_id}").text
    assert "Your site isn&#39;t live yet" in en and "Your homepage is a placeholder page." in en
    assert en.count("No score until your real site is live.") == 2 and "stroke-dasharray" not in en
    assert "האתר שלכם עוד לא באוויר" in he and he.count("אין ציון עד שהאתר האמיתי יעלה.") == 2


SEO_RESULT = {"available": True, "by_lang": {
    lang: {"score": 64, "checks": [
        {"id": "links", "status": "warn", "title": f"links-{lang}", "detail": f"about-404-{lang}", "fix": "", "weight": 3},
        {"id": "title", "status": "pass", "title": f"title-{lang}", "detail": "ok", "fix": "", "weight": 3},
        {"id": "speed_score", "status": "unknown", "title": "speed", "detail": f"quota-{lang}", "fix": "", "weight": 0}]}
    for lang in ("he", "en")}}


@pytest.mark.parametrize("with_seo", [False, True])
def test_report_sections_scores_and_fallback_fixes(tmp_path, with_seo):
    """The report is built from the stored result only, so geo_seo on disk (or not) doesn't matter."""
    r = sample_result()
    r["geo"]["checks"].append({"id": "links", "status": "warn", "title": "Your menu links work", "weight": 3,
                               "found": "Broken: 'About' (/about) returns HTTP 404.", "why": "", "fix": "Fix it."})
    if with_seo:
        r["seo"] = SEO_RESULT
        r["pagespeed"] = {"available": True, "data": {"status": "unknown", "error": "quota"}, "has_key": False}
        r["modules"].update(seo=True, pagespeed=True)
    client, _, job_id = report_client(tmp_path, r)
    he = client.get(f"/r/{job_id}").text
    en = client.get(f"/en/r/{job_id}").text
    assert '<html lang="he" dir="rtl">' in he and '<html lang="en" dir="ltr">' in en
    for sec in ("crawlers", "content", "business", "speed", "seo"):
        assert f'id="sec-{sec}"' in he and f'id="sec-{sec}"' in en
    assert "Fix these first" in en and "תקנו את אלה קודם" in he
    fixes = re.search(r'<ol class="fix-list">(.*?)</ol>', en, re.S).group(1)
    assert fixes.index("Business details labeled") < fixes.index("AI and search tools")   # fail before warn
    assert "פרטי העסק מסומנים למכונות" in he and "PerplexityBot is blocked." in en
    assert "PerplexityBot is blocked." not in he and 'lang="en" dir="ltr"' not in he   # old result: no English
    assert "data-copy" in en and "User-agent: PerplexityBot" in en
    assert 'stroke-dasharray="179.7 326.73"' in en                                       # GEO 55
    if not with_seo:
        assert "A full SEO check will appear here soon." in en and "בדיקת SEO מלאה תופיע כאן בקרוב." in he
        assert en.count("returns HTTP 404") == 1                                          # GEO's links check
        return
    assert "A full SEO check will appear here soon." not in en and 'stroke-dasharray="209.1 326.73"' in en   # SEO 64
    assert "returns HTTP 404" not in en and en.count("about-404-en") == 1 and he.count("about-404-he") == 1
    assert "needs a free Google API key (PAGESPEED_API_KEY)" in en and "quota-en" not in en
    assert "מפתח API חינמי של Google (PAGESPEED_API_KEY)" in he
    assert "rel=\"nofollow noopener noreferrer\"" in en


def test_hebrew_report_of_a_real_audit_has_no_english_sentences(tmp_path):
    result = run_real(Engine(demo_settings(tmp_path / "a"), seo_mod=None, ai_mod=None))
    client, _, job_id = report_client(tmp_path / "b", result)
    he = client.get(f"/r/{job_id}").text
    text = re.sub(r"<(pre|script|style|code)\b.*?</\1>", " ", he, flags=re.S)       # code and snippets
    text = re.sub(r"<[^>]+>", " ", text)
    english = re.findall(r"[A-Za-z][A-Za-z'’]*(?:[ ,]+[A-Za-z][A-Za-z'’]*){3,}", html_escape_undo(text))
    assert english == [], english
    checks = [c for c in result["geo"]["checks"]]
    assert checks and all(c["he"]["found"] and c["he"]["found"] in html_escape_undo(he) for c in checks
                          if c["status"] != "info" or c["he"]["found"])


def html_escape_undo(s: str) -> str:
    import html
    return html.unescape(s)


def test_report_uses_ranked_fixes_and_seo_and_speed_when_available(tmp_path):
    r = sample_result()
    r["geo"]["has_fixes"] = True
    r["geo"]["fixes"] = [{"id": "schema", "title": "Describe your business in code", "why": "w", "how": "Paste it.",
                          "effort": "easy", "impact": 7.0, "status": "fail", "snippet": '{"@type": "Bakery"}',
                          "snippet_type": "json-ld", "where_to_put": "In the head",
                          "he": {"title": "לתאר את העסק בקוד", "why": "ו", "how": "הדביקו."}}]
    r["seo"] = {"available": True, "by_lang": {
        "he": {"score": 81, "checks": [{"id": "title_length", "status": "fail", "title": "כותרת", "detail": "ארוכה",
                                        "fix": "קצרו", "weight": 3},
                                       {"id": "lcp", "status": "warn", "title": "LCP", "detail": "3.9s", "fix": "",
                                        "weight": 4}]},
        "en": {"score": 81, "checks": [{"id": "title_length", "status": "fail", "title": "Title too long",
                                        "detail": "72 chars", "fix": "Shorten", "weight": 3}]}}}
    r["pagespeed"] = {"available": True, "data": json.loads((Path_web() / "demo_site" / "pagespeed.json")
                                                            .read_text(encoding="utf-8"))}
    r["modules"].update(seo=True, pagespeed=True, fixes=True)
    client, _, job_id = report_client(tmp_path, r)
    he, en = client.get(f"/r/{job_id}").text, client.get(f"/en/r/{job_id}").text
    assert "לתאר את העסק בקוד" in he and "Describe your business in code" in en
    assert "השפעה: גבוהה" in he and "Effort: easy" in en
    assert "Title too long" in en and "כותרת" in he
    assert 'class="speed-num">62<' in en and "3.9 s" in en and "180 ms" in en
    lcp_pos = he.index('id="sec-speed"')
    assert he.index(">LCP<", lcp_pos) < he.index('id="sec-seo"')                        # speed checks in speed
    assert 'stroke-dasharray="264.7 326.73"' in en                                       # SEO 81
    assert "Coming soon" not in en


def Path_web():
    from pathlib import Path
    return Path(__file__).resolve().parents[1] / "web"


def test_ai_result_is_labelled_as_sample_data(tmp_path):
    client, _, job_id = report_client(tmp_path)
    assert 'id="ai-form"' in client.get(f"/r/{job_id}").text
    client.post("/api/ai-check", json={"job_id": job_id, "email": "a@b.co", "consent": True})
    wait_ai(client, job_id)
    frag_he = client.get(f"/r/{job_id}/ai", params={"lang": "he"}).text
    frag_en = client.get(f"/r/{job_id}/ai", params={"lang": "en"}).text
    assert "נתונים לדוגמה - לא תשובות אמיתיות" in frag_he and "Sample data - not real answers" in frag_en
    assert "25%" in frag_en and "Rival Ltd" in frag_en and "Gemini: mentioned in 1 of 4 answers" in frag_en
    page = client.get(f"/en/r/{job_id}").text
    assert "Sample data - not real answers" in page and 'id="ai-form"' not in page
    assert client.get("/r/doesnotexist123/ai").status_code == 404


def test_ai_refused_and_unavailable_render(tmp_path):
    engine = FakeEngine(ai_result={"ok": False, "refused": "daily_limit", "demo": False})
    client, _ = make_client(tmp_path, engine=engine, demo_site=True)
    job_id = finished_job(client)
    client.post("/api/ai-check", json={"job_id": job_id, "email": "a@b.co", "consent": True})
    wait_ai(client, job_id)
    assert "limit of checks" in client.get(f"/r/{job_id}/ai", params={"lang": "en"}).text
    client, _ = make_client(tmp_path / "u", engine=FakeEngine(ai=False), demo_site=True)
    job_id = finished_job(client)
    client.post("/api/ai-check", json={"job_id": job_id, "email": "a@b.co", "consent": True})
    assert "הבדיקה הזו תעלה בקרוב" in client.get(f"/r/{job_id}").text


def test_progress_and_error_pages(tmp_path):
    gate = threading.Event()
    client, _ = make_client(tmp_path, engine=FakeEngine(gate=gate), demo_site=True)
    job_id = start(client)
    html = client.get(f"/r/{job_id}").text
    assert 'http-equiv="refresh"' in html and 'data-step="fetch"' in html and f'data-job="{job_id}"' in html
    assert "קוראים את האתר" in html and "Reading your site" in client.get(f"/en/r/{job_id}").text
    gate.set()
    client, _ = make_client(tmp_path / "e", engine=FakeEngine(fail=True), demo_site=True)
    job_id = start(client)
    wait_job(client, job_id)
    html = client.get(f"/en/r/{job_id}").text
    assert "Something went wrong" in html and "Try again" in html and 'http-equiv="refresh"' not in html


def test_not_found_pages(tmp_path):
    client, _ = make_client(tmp_path)
    r = client.get("/r/doesnotexist123")
    assert r.status_code == 404 and "הדף לא נמצא" in r.text and 'dir="rtl"' in r.text
    r = client.get("/en/r/doesnotexist123")
    assert r.status_code == 404 and "Page not found" in r.text
    assert client.get("/en/some/where").status_code == 404 and "Page not found" in client.get("/en/x").text


def test_form_post_without_javascript(tmp_path):
    client, _ = make_client(tmp_path, demo_site=True)
    r = client.post("/audit", data={"url": "shop.example.com", "lang": "en"}, follow_redirects=False)
    assert r.status_code == 303 and r.headers["location"].startswith("/en/r/")
    r = client.post("/audit", data={"url": "http://127.0.0.1/", "lang": "en"}, follow_redirects=False)
    assert r.status_code == 400 and "not an IP address" in r.text and 'value="http://127.0.0.1/"' in r.text
    r = client.post("/audit", data={"url": "shop.example.com"}, headers={"Origin": "https://evil.example"},
                    follow_redirects=False)
    assert r.status_code == 404


def test_i18n_keys_and_placeholders_in_sync():
    he, en = i18n.STRINGS["he"], i18n.STRINGS["en"]
    assert set(he) == set(en), set(he) ^ set(en)
    fields = re.compile(r"\{(\w+)\}")
    for key in he:
        assert sorted(fields.findall(he[key])) == sorted(fields.findall(en[key])), key
        assert he[key].strip() and en[key].strip(), key
    assert set(i18n.JS_KEYS) <= set(he)
    for code in ("empty", "invalid", "scheme", "port", "userinfo", "ip_literal", "local", "private", "dns",
                 "rate_limited", "ip_busy", "server_busy", "not_found", "email", "consent", "phone"):
        assert f"err_{code}" in he, code
    import geo_audit
    assert set(getattr(geo_audit, "TITLES", {})) <= set(i18n_checks.CHECKS_HE)
    assert set(getattr(geo_audit, "PROFILES", {})) <= set(i18n_checks.PROFILE_LABELS)
    assert all(len(v) == 3 and all(v) for v in i18n_checks.CHECKS_HE.values())


def test_full_flow_with_real_engine_on_demo_site(tmp_path):
    """The whole thing offline: real geo_audit through DEMO_SITE, then the report in both languages."""
    app = create_app(Settings(data_dir=tmp_path, demo_site=True))
    client = TestClient(app)
    job_id = start(client, "www.demo-bakery.co.il")
    st = wait_job(client, job_id, timeout=30)
    assert st["status"] == "done", st
    he, en = client.get(f"/r/{job_id}").text, client.get(f"/en/r/{job_id}").text
    assert "מאפיית השקד" in he and "Report for demo-bakery.co.il" in en
    assert "AI crawler access" in en and "גישה של סורקי AI" in he
    assert_csp_clean(he)
    assert_csp_clean(en)


@pytest.mark.parametrize("site, url", [("bot_challenge", "https://challenge.test/"),
                                       ("cloudflare_403", "https://www.blocked-plumbing.test/")])
def test_block_page_title_is_not_the_business_name(tmp_path, site, url):
    """Live: firestorm.coop (Anubis) came back named "Making sure you're not a bot!" and mtdunnplumbing.com
    (Cloudflare 403) "Attention Required!": the engine's fallback read the block page's title."""
    from concurrent.futures import ThreadPoolExecutor

    from test_audit import FakeSession
    from web.analysis import business_view
    engine = Engine(Settings(data_dir=tmp_path, run_pagespeed=False), seo_mod=None, ai_mod=None)
    with ThreadPoolExecutor(1) as pool:
        result = engine.run_audit(url, session=FakeSession(site), pool=pool)
    assert result["geo"]["problem"]["kind"] in ("challenge", "blocked")
    assert result["business"]["name"] == ""
    assert business_view(result, "en")["name"] is None and business_view(result, "he")["name"] is None


def test_real_audit_shape_profile_fixes_and_less_relevant_checks(tmp_path):
    """geo_audit's real JSON on a B2B fixture: profile, ranked bilingual fixes, 'info' checks with base_status."""
    from test_audit import FakeSession
    engine = Engine(Settings(data_dir=tmp_path, run_pagespeed=False), seo_mod=None, ai_mod=None)
    from concurrent.futures import ThreadPoolExecutor
    with ThreadPoolExecutor(1) as pool:
        result = engine.run_audit("https://b2b-parts.test/", session=FakeSession("b2b_no_hours"), pool=pool)
    geo = result["geo"]
    assert geo["has_fixes"] and geo["fixes"] and all("he" in f for f in geo["fixes"])
    hours = next(c for c in geo["checks"] if c["id"] == "hours")
    assert hours["status"] == "info" and hours["base_status"] == "fail"

    client, ctx = make_client(tmp_path / "app", engine=FakeEngine(result=result), demo_site=True)
    job_id = finished_job(client)
    he, en = client.get(f"/r/{job_id}").text, client.get(f"/en/r/{job_id}").text
    first = geo["fixes"][0]
    assert first["he"]["title"] in he and first["title"] in en and first["title"] not in he
    assert "B2B (יצרן, סיטונאי, יבואן)" in he and "B2B (manufacturer, wholesaler, importer)" in en
    assert "פחות חשוב לסוג העסק שלכם" in he and "Matters less for your business type" in en
    assert str(html_escape(hours["profile_note"])) in en and "לא נכללת בציון" in he
    assert_csp_clean(he)
    assert_csp_clean(en)


def test_speed_section_explains_a_missing_or_used_up_pagespeed_key():
    from web.report import speed_view
    no_key = {"pagespeed": {"available": True, "data": {"status": "unknown", "error": "quota"}, "has_key": False}}
    keyed = {"pagespeed": {"available": True, "data": {"status": "unknown", "error": "quota"}, "has_key": True}}
    assert "PAGESPEED_API_KEY" in speed_view(no_key, "en")["message"]
    assert "PAGESPEED_API_KEY" in speed_view(no_key, "he")["message"]
    assert "daily limit" in speed_view(keyed, "en")["message"]
    assert speed_view({"pagespeed": {"available": True, "data": {"status": "unknown", "error": "timeout"}}},
                      "en")["message"] == ""


def test_ai_result_follows_the_page_language(tmp_path):
    """Asked for on the Hebrew page, read on the English one: verdict and insights switch language."""
    import geo_ai_light
    business = {"name": "מאפיית השקד", "domain": "demo-bakery.co.il", "category_he": "מאפייה", "category_en": "bakery",
                "city": "רעננה", "country": "IL", "profile": "restaurant"}
    real = geo_ai_light.run_light_check(business, demo=True, lang="he")
    client, _ = make_client(tmp_path, engine=FakeEngine(ai_result=real), demo_site=True)
    job_id = finished_job(client)
    client.post("/api/ai-check", json={"job_id": job_id, "email": "a@b.co", "consent": True, "lang": "he"})
    assert wait_ai(client, job_id)["status"] == "done"
    he, en = client.get(f"/r/{job_id}").text, client.get(f"/en/r/{job_id}").text
    assert real["overall"]["verdict_text"] in he and real["insights"][0].split(":")[0] in he
    assert geo_ai_light.text("en", "verdict_" + real["overall"]["verdict"]) in en
    assert real["by_lang"]["en"]["insights"][0].split(":")[0] in en
    assert real["overall"]["verdict_text"] not in en


def test_privacy_page_in_both_languages_linked_from_footer_and_consent_boxes(tmp_path):
    client, _, job_id = report_client(tmp_path)
    he, en = client.get("/privacy"), client.get("/en/privacy")
    assert he.status_code == en.status_code == 200
    assert '<html lang="he" dir="rtl">' in he.text and "מדיניות פרטיות" in he.text and "טיוטה" in he.text
    assert "DRAFT" in en.text and "Israeli privacy law" in en.text
    for page in (he.text, en.text):
        assert "[FILL IN: contact email]" in page and "30" in page and "hash" in page
        assert_csp_clean(page)
    assert 'href="/en/privacy"' in he.text and 'href="/privacy"' in en.text          # language switch
    for path, link in (("/", "/privacy"), ("/en", "/en/privacy"), (f"/r/{job_id}", "/privacy"),
                       (f"/en/r/{job_id}", "/en/privacy")):
        page = client.get(path).text
        assert f'href="{link}"' in page                                              # footer
    report = client.get(f"/r/{job_id}").text
    for box in ("ai-consent", "c-consent"):
        label = re.search(rf'<label for="{box}">(.*?)</label>', report, re.S).group(1)
        assert 'href="/privacy"' in label
