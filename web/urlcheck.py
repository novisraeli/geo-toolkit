"""Which web addresses the site may visit (SSRF protection, part 1: the rules).

- only http/https on ports 80/443, no user:password@ in the address
- no raw IP addresses (any notation) and no local names (localhost, *.local, *.internal, ...)
- every IP the name resolves to must be public: no private, loopback, link-local, multicast,
  reserved, shared (CGNAT) or cloud-metadata addresses, for IPv4 and IPv6, including IPv4
  addresses hidden inside IPv6 (mapped, 6to4, Teredo, NAT64)

safe_http.py applies the same rules on every redirect hop and at connect time."""

from __future__ import annotations

import ipaddress
import re
import socket
from urllib.parse import urlsplit, urlunsplit

ALLOWED_SCHEMES = ("http", "https")
ALLOWED_PORTS = (80, 443)
MAX_URL_LEN = 2000
BLOCKED_SUFFIXES = (".localhost", ".local", ".localdomain", ".internal", ".intranet", ".lan", ".home",
                    ".home.arpa", ".corp", ".arpa", ".test", ".invalid", ".onion")
METADATA_IPS = {ipaddress.ip_address(a) for a in (
    "169.254.169.254", "169.254.170.2", "169.254.169.253", "100.100.100.200", "192.0.0.192",
    "fd00:ec2::254", "fd00:ec2::23")}
NAT64 = ipaddress.ip_network("64:ff9b::/96")
LABEL_RE = re.compile(r"^(?!-)[a-z0-9-]{1,63}(?<!-)$")
NUMERIC_HOST_RE = re.compile(r"^(?:0x[0-9a-f]*|\d+)(?:\.(?:0x[0-9a-f]*|\d+))*\.?$", re.I)

# Indirection so tests can fake DNS. Never call socket.getaddrinfo directly in this package.
_getaddrinfo = socket.getaddrinfo


class UnsafeURL(ValueError):
    """The address isn't allowed. `code` picks the message shown to the visitor."""

    def __init__(self, code: str, detail: str = ""):
        super().__init__(f"{code}: {detail}" if detail else code)
        self.code = code


def ip_is_blocked(addr) -> bool:
    """True for any address that isn't a normal public internet address."""
    try:
        ip = addr if isinstance(addr, (ipaddress.IPv4Address, ipaddress.IPv6Address)) \
            else ipaddress.ip_address(str(addr).split("%", 1)[0])
    except ValueError:
        return True
    if ip.version == 6:
        embedded = ip.ipv4_mapped or ip.sixtofour or (ip.teredo[1] if ip.teredo else None)
        if embedded is None and ip in NAT64:
            embedded = ipaddress.IPv4Address(int(ip) & 0xFFFFFFFF)
        if embedded is not None and ip_is_blocked(embedded):
            return True
    return (ip in METADATA_IPS or not ip.is_global or ip.is_private or ip.is_loopback or ip.is_link_local
            or ip.is_multicast or ip.is_reserved or ip.is_unspecified)


def _ascii_host(host: str) -> str:
    host = (host or "").strip().rstrip(".").lower()
    if not host:
        raise UnsafeURL("invalid", "no host")
    try:
        ascii_host = host.encode("idna").decode("ascii")
    except UnicodeError as exc:
        raise UnsafeURL("invalid", "bad host name") from exc
    return ascii_host.lower()


def check_host_name(host: str) -> str:
    """The ASCII (punycode) host, or UnsafeURL for IP literals, local names and malformed names."""
    raw = (host or "").strip().strip("[]")
    try:
        ipaddress.ip_address(raw.split("%", 1)[0])
        is_ip = True
    except ValueError:
        is_ip = False
    if is_ip or NUMERIC_HOST_RE.match(raw):      # 10.0.0.1, ::1, 2130706433, 0x7f.1, 127.1 ...
        raise UnsafeURL("ip_literal", raw)
    h = _ascii_host(raw)
    if h == "localhost" or h.endswith(BLOCKED_SUFFIXES):
        raise UnsafeURL("local", h)
    labels = h.split(".")
    if len(labels) < 2 or len(h) > 253 or not all(LABEL_RE.match(lb) for lb in labels):
        raise UnsafeURL("invalid", h)
    if labels[-1].isdigit():
        raise UnsafeURL("ip_literal", h)
    return h


def check_url(url: str) -> tuple[str, str, int]:
    """Static checks (no DNS): (scheme, ascii_host, port) or UnsafeURL."""
    if not url or len(url) > MAX_URL_LEN or any(ord(c) < 33 or c == "\\" for c in url):
        raise UnsafeURL("invalid", "malformed address")
    try:
        p = urlsplit(url)
        port = p.port
    except ValueError as exc:
        raise UnsafeURL("invalid", str(exc)) from exc
    scheme = p.scheme.lower()
    if scheme not in ALLOWED_SCHEMES:
        raise UnsafeURL("scheme", scheme)
    if p.username is not None or p.password is not None or "@" in p.netloc:
        raise UnsafeURL("userinfo")
    port = port or (443 if scheme == "https" else 80)
    if port not in ALLOWED_PORTS:
        raise UnsafeURL("port", str(port))
    return scheme, check_host_name(p.hostname or ""), port


def resolve_public(host: str, port: int) -> list[tuple[int, str]]:
    """Resolve `host` and return [(family, ip)]. UnsafeURL('private') if ANY address is blocked,
    UnsafeURL('dns') if it doesn't resolve."""
    try:
        infos = _getaddrinfo(host, port, 0, socket.SOCK_STREAM)
    except (socket.gaierror, UnicodeError, OSError) as exc:
        raise UnsafeURL("dns", host) from exc
    out: list[tuple[int, str]] = []
    for family, _type, _proto, _canon, sockaddr in infos:
        ip = str(sockaddr[0]).split("%", 1)[0]
        if ip_is_blocked(ip):
            raise UnsafeURL("private", f"{host} -> {ip}")
        if (family, ip) not in out:
            out.append((family, ip))
    if not out:
        raise UnsafeURL("dns", host)
    return out


def normalize_url(raw: str) -> str:
    """What the visitor typed -> 'https://example.co.il/'. Adds https://, lower-cases the scheme and
    host (punycode for Hebrew names), drops the fragment and default ports. UnsafeURL if not allowed."""
    url = (raw or "").strip()
    if not url:
        raise UnsafeURL("empty")
    if not re.match(r"^[a-z][a-z0-9+.-]*://", url, re.I):
        if re.match(r"^[a-z][a-z0-9+.-]*:", url, re.I) and not re.match(r"^[^:/]+:\d+(?:/|$)", url):
            raise UnsafeURL("scheme", url.split(":", 1)[0])     # mailto:, javascript:, file: ...
        url = "https://" + url.lstrip("/")
    scheme, host, port = check_url(url)
    p = urlsplit(url)
    default = 443 if scheme == "https" else 80
    netloc = host if port == default else f"{host}:{port}"
    return urlunsplit((scheme, netloc, p.path or "/", p.query, ""))


def check_public(url: str) -> list[tuple[int, str]]:
    """Static checks plus DNS: the URL's host must resolve only to public addresses."""
    _scheme, host, port = check_url(url)
    return resolve_public(host, port)
