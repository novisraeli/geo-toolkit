"""A session wrapper that remembers every page it fetched during one audit.

The audit crawls the site once through it. When a module can't work from the crawl snapshot
directly (e.g. it only offers audit(url, session=...)), it gets this session and its requests are
answered from memory, so the scanned site isn't hit twice."""

from __future__ import annotations

import datetime as dt

import requests
from requests.structures import CaseInsensitiveDict

MAX_BODY = 3_000_000
TEXTUAL = ("html", "xml", "text", "json", "javascript")


def _ua(headers) -> str:
    return str((headers or {}).get("User-Agent", "")) if headers else ""


class _Recorded:
    __slots__ = ("url", "status", "headers", "body", "elapsed", "reason")

    def __init__(self, r: requests.Response, body: bytes):
        self.url = r.url
        self.status = r.status_code
        self.headers = CaseInsensitiveDict(r.headers or {})
        self.body = body
        self.elapsed = getattr(r, "elapsed", dt.timedelta(0))
        self.reason = getattr(r, "reason", "")

    def response(self, request_url: str) -> requests.Response:
        out = requests.Response()
        out.status_code = self.status
        out.url = self.url or request_url
        out.headers = CaseInsensitiveDict(self.headers)
        out.reason = self.reason
        out.elapsed = self.elapsed
        out._content = self.body
        out._content_consumed = True
        out.encoding = requests.utils.get_encoding_from_headers(out.headers)
        return out


def _read_body(r: requests.Response) -> bytes:
    ctype = r.headers.get("Content-Type", "").lower() if r.headers else ""
    if ctype and not any(t in ctype for t in TEXTUAL):
        return b""                                   # images, PDFs ...: nobody needs the bytes
    chunks, total = [], 0
    for chunk in r.iter_content(65536):
        if chunk:
            chunks.append(chunk)
            total += len(chunk)
            if total >= MAX_BODY:
                break
    return b"".join(chunks)[:MAX_BODY]


class RecordingSession:
    """Duck-typed requests.Session: get() is cached by (url, user agent); other calls pass through."""

    def __init__(self, inner):
        self.inner = inner
        self.cache: dict[tuple[str, str, bool], tuple[_Recorded, list[_Recorded]]] = {}
        self.errors: dict[tuple[str, str, bool], Exception] = {}
        self.hits = 0

    def __getattr__(self, name):                     # head(), post(), headers ... -> the real session
        return getattr(self.inner, name)

    def _lookup(self, url: str, ua: str, redirects: bool):
        key = (url, ua, redirects)
        if key in self.cache or key in self.errors:
            return key
        if "simulating" in ua:                       # a simulated AI crawler must get its own visit
            return None
        # A module with its own user agent gets our normal (non-crawler) visit of the same URL.
        for k in list(self.cache) + list(self.errors):
            if k[0] == url and k[2] == redirects and "simulating" not in k[1]:
                return k
        return None

    def get(self, url, params=None, headers=None, timeout=None, allow_redirects=True, stream=False, **kw):
        if params or kw.get("data") or kw.get("json"):
            return self.inner.get(url, params=params, headers=headers, timeout=timeout,
                                  allow_redirects=allow_redirects, stream=stream, **kw)
        ua = _ua(headers)
        key = self._lookup(url, ua, bool(allow_redirects))
        if key is not None:
            self.hits += 1
            if key in self.errors:
                raise self.errors[key]
            final, history = self.cache[key]
            resp = final.response(url)
            resp.history = [h.response(url) for h in history]
            return resp
        key = (url, ua, bool(allow_redirects))
        try:
            r = self.inner.get(url, headers=headers, timeout=timeout, allow_redirects=allow_redirects,
                               stream=True, **kw)
        except requests.exceptions.RequestException as exc:
            self.errors[key] = exc
            raise
        try:
            final = _Recorded(r, _read_body(r))
            history = [_Recorded(h, b"") for h in (r.history or [])]
        finally:
            r.close()
        self.cache[key] = (final, history)
        resp = final.response(url)
        resp.history = [h.response(url) for h in history]
        return resp
