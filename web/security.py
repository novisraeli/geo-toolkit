"""HTTP-level protections: security headers (strict CSP), client IP, JSON body limits, same-origin
check for POSTs, honeypot, and input validation for leads."""

from __future__ import annotations

import json
import re
from urllib.parse import urlsplit

from starlette.requests import Request

CSP = ("default-src 'none'; script-src 'self'; style-src 'self'; img-src 'self' data:; font-src 'self'; "
       "connect-src 'self'; form-action 'self'; base-uri 'none'; frame-ancestors 'none'; manifest-src 'self'")
SECURITY_HEADERS = {
    "Content-Security-Policy": CSP,
    "X-Content-Type-Options": "nosniff",
    "X-Frame-Options": "DENY",
    "Referrer-Policy": "strict-origin-when-cross-origin",
    "Permissions-Policy": "camera=(), microphone=(), geolocation=(), payment=(), usb=()",
    "Cross-Origin-Opener-Policy": "same-origin",
    "Cross-Origin-Resource-Policy": "same-origin",
}
MAX_JSON_BYTES = 8 * 1024
HONEYPOT_FIELD = "website"          # hidden from people; bots fill it in
EMAIL_RE = re.compile(r"^[A-Za-z0-9._%+'-]{1,64}@(?:[A-Za-z0-9](?:[A-Za-z0-9-]{0,61}[A-Za-z0-9])?\.)+[A-Za-z]{2,24}$")
PHONE_RE = re.compile(r"^\+?[0-9][0-9\s().-]{5,24}$")
CONTROL_RE = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f‪-‮⁦-⁩]")


class BadRequest(Exception):
    def __init__(self, code: str, status: int = 400):
        super().__init__(code)
        self.code, self.status = code, status


def client_ip(request: Request, trust_proxy: bool = False) -> str:
    if trust_proxy:
        fwd = request.headers.get("x-forwarded-for", "")
        if fwd:
            return fwd.split(",")[0].strip()[:64]
    return request.client.host if request.client else "unknown"


def check_same_origin(request: Request) -> None:
    """Refuse cross-site POSTs (CSRF): when the browser says where the request came from, it must be us."""
    origin = request.headers.get("origin") or ""
    if not origin:
        return                      # same-origin GET-style tools, curl, tests; JSON-only APIs still apply
    host = request.headers.get("host", "")
    if origin == "null" or urlsplit(origin).netloc.lower() != host.lower():
        raise BadRequest("forbidden", 403)


async def read_json(request: Request) -> dict:
    ctype = request.headers.get("content-type", "").split(";")[0].strip().lower()
    if ctype != "application/json":
        raise BadRequest("bad_request", 415)
    length = request.headers.get("content-length")
    if length and length.isdigit() and int(length) > MAX_JSON_BYTES:
        raise BadRequest("too_large", 413)
    body = await request.body()
    if len(body) > MAX_JSON_BYTES:
        raise BadRequest("too_large", 413)
    try:
        data = json.loads(body.decode("utf-8"))
    except (UnicodeDecodeError, ValueError):
        raise BadRequest("bad_request") from None
    if not isinstance(data, dict):
        raise BadRequest("bad_request")
    return data


def is_bot(data: dict) -> bool:
    return bool(str(data.get(HONEYPOT_FIELD) or "").strip())


def clean(value, max_len: int) -> str:
    s = CONTROL_RE.sub("", str(value or "")).strip()
    return s[:max_len]


def valid_email(value) -> str:
    """The email (domain lower-cased) or '' when it isn't a plausible address."""
    s = clean(value, 254)
    if not EMAIL_RE.match(s) or ".." in s:
        return ""
    local, domain = s.rsplit("@", 1)
    return f"{local}@{domain.lower()}"


def valid_phone(value) -> str | None:
    """'' when empty, the phone when plausible, None when invalid."""
    s = clean(value, 30)
    if not s:
        return ""
    return s if PHONE_RE.match(s) else None


def lang_of(value, default: str = "he") -> str:
    return value if value in ("he", "en") else default
