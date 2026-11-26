"""A requests.Session that can only reach public web servers (SSRF protection, part 2: enforcement).

- GuardedAdapter.send() checks scheme, port and host name of EVERY request, and requests calls
  send() again for each redirect hop, so a redirect to http://10.0.0.1/ or :8080 is refused.
- The connection classes resolve the name themselves, refuse it if any address is private, and
  connect to the address they just checked. There's no second DNS lookup, so DNS rebinding (public
  answer for the check, private answer for the connect) doesn't work. TLS still verifies the name.
- Environment proxies are ignored (a proxy would hide the real destination).
- A deadline and a request cap bound the work one audit can cause."""

from __future__ import annotations

import socket
import time

import requests
from requests.adapters import HTTPAdapter
from urllib3.connection import HTTPConnection, HTTPSConnection
from urllib3.connectionpool import HTTPConnectionPool, HTTPSConnectionPool
from urllib3.exceptions import ConnectTimeoutError, NameResolutionError, NewConnectionError
from urllib3.util import connection as u3conn

from . import urlcheck
from .urlcheck import UnsafeURL

# Indirection so tests can fake the socket layer.
_create_connection = u3conn.create_connection


class BlockedRequest(requests.exceptions.ConnectionError):
    """The request was refused by the SSRF guard (never sent)."""

    def __init__(self, url: str, code: str):
        super().__init__(f"blocked for safety ({code}): {url}")
        self.url, self.code = url, code


class _GuardedConnectionMixin:
    def _new_conn(self) -> socket.socket:
        host, port = self._dns_host, self.port
        try:
            addrs = urlcheck.resolve_public(host, port)
        except UnsafeURL as exc:
            if exc.code == "dns":
                raise NameResolutionError(self.host, self, socket.gaierror(str(exc))) from exc
            raise
        last: Exception | None = None
        for _family, ip in addrs:
            try:
                return _create_connection((ip, port), self.timeout, source_address=self.source_address,
                                          socket_options=self.socket_options)
            except socket.timeout as exc:
                last = ConnectTimeoutError(self, f"Connection to {self.host} timed out.")
            except OSError as exc:
                last = NewConnectionError(self, f"Failed to establish a new connection: {exc}")
        raise last or NewConnectionError(self, "no address")


class GuardedHTTPConnection(_GuardedConnectionMixin, HTTPConnection):
    pass


class GuardedHTTPSConnection(_GuardedConnectionMixin, HTTPSConnection):
    pass


class GuardedHTTPPool(HTTPConnectionPool):
    ConnectionCls = GuardedHTTPConnection


class GuardedHTTPSPool(HTTPSConnectionPool):
    ConnectionCls = GuardedHTTPSConnection


class GuardedAdapter(HTTPAdapter):
    def __init__(self, session: "SafeSession", **kw):
        self.safe_session = session
        super().__init__(max_retries=0, **kw)

    def init_poolmanager(self, *args, **kwargs):
        super().init_poolmanager(*args, **kwargs)
        self.poolmanager.pool_classes_by_scheme = {"http": GuardedHTTPPool, "https": GuardedHTTPSPool}

    def proxy_manager_for(self, proxy, **kwargs):
        raise BlockedRequest(str(proxy), "proxy")

    def send(self, request, stream=False, timeout=None, verify=True, cert=None, proxies=None):
        s = self.safe_session
        if proxies and any(proxies.values()):
            raise BlockedRequest(request.url, "proxy")
        try:
            urlcheck.check_url(request.url)
        except UnsafeURL as exc:
            s.blocked.append((request.url, exc.code))
            raise BlockedRequest(request.url, exc.code) from exc
        s.request_count += 1
        if s.request_count > s.max_requests:
            raise BlockedRequest(request.url, "too_many_requests")
        timeout = s.clamp_timeout(timeout)
        try:
            return super().send(request, stream=stream, timeout=timeout, verify=verify, cert=cert, proxies=None)
        except UnsafeURL as exc:                      # raised at connect time by the connection class
            s.blocked.append((request.url, exc.code))
            raise BlockedRequest(request.url, exc.code) from exc


class SafeSession(requests.Session):
    """Use for every request to a visitor-supplied site."""

    def __init__(self, deadline: float | None = None, max_requests: int = 60, max_redirects: int = 5):
        super().__init__()
        self.trust_env = False
        self.max_redirects = max_redirects
        self.deadline = deadline                     # time.monotonic() value, or None
        self.max_requests = max_requests
        self.request_count = 0
        self.blocked: list[tuple[str, str]] = []
        adapter = GuardedAdapter(self)
        self.adapters.clear()
        self.mount("https://", adapter)
        self.mount("http://", adapter)

    def clamp_timeout(self, timeout):
        if self.deadline is None:
            return timeout
        left = self.deadline - time.monotonic()
        if left <= 0:
            raise requests.exceptions.Timeout("the audit's time limit was reached")
        if timeout is None:
            return left
        if isinstance(timeout, tuple):
            return tuple(left if t is None else min(t, left) for t in timeout)
        return min(timeout, left)
