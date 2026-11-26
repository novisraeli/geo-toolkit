"""DEMO_SITE mode: serve a bundled sample business site (web/demo_site/) instead of the internet.

With DEMO_SITE=1 every audit reads these files, whatever address is typed, and PageSpeed gets a
canned answer, so the whole flow can be shown offline. Tests use DemoSession the same way."""

from __future__ import annotations

import io
import json
from pathlib import Path
from urllib.parse import urljoin, urlsplit

import requests
from requests.structures import CaseInsensitiveDict

DEMO_DIR = Path(__file__).resolve().parent / "demo_site"
TYPES = {".html": "text/html; charset=utf-8", ".txt": "text/plain; charset=utf-8",
         ".xml": "application/xml", ".json": "application/json"}


class DemoSession:
    """Duck-typed requests.Session over a folder: routes.json maps paths to files (or redirects)."""

    def __init__(self, folder: Path | str = DEMO_DIR, deadline: float | None = None):
        self.dir = Path(folder)
        self.routes = json.loads((self.dir / "routes.json").read_text(encoding="utf-8"))
        self.deadline = deadline
        self.blocked: list = []
        self.calls: list[str] = []

    def _response(self, url: str, status: int, body: bytes, ctype: str, location: str = "") -> requests.Response:
        r = requests.Response()
        r.status_code, r.url = status, url
        r.headers = CaseInsensitiveDict({"Content-Type": ctype, **({"Location": location} if location else {})})
        r.raw = io.BytesIO(body)
        r.encoding = requests.utils.get_encoding_from_headers(r.headers)
        return r

    def _serve(self, url: str) -> requests.Response:
        p = urlsplit(url)
        if p.hostname and p.hostname.endswith("googleapis.com"):
            route = self.routes.get("@pagespeed")
        else:
            route = self.routes.get(p.path or "/") or self.routes.get((p.path or "/").rstrip("/"))
        if route is None:
            return self._response(url, 404, b"<html><head><title>Not found</title></head><body>Not found</body></html>",
                                  TYPES[".html"])
        if "redirect" in route:
            return self._response(url, route.get("status", 301), b"", TYPES[".html"], urljoin(url, route["redirect"]))
        f = self.dir / route["file"]
        return self._response(url, route.get("status", 200), f.read_bytes(), TYPES.get(f.suffix, "text/plain"))

    def get(self, url, params=None, headers=None, timeout=None, allow_redirects=True, stream=False, **kw):
        self.calls.append(url)
        history = []
        for _ in range(6):
            r = self._serve(url)
            if allow_redirects and r.status_code in (301, 302, 303, 307, 308):
                history.append(r)
                url = r.headers["Location"]
                continue
            r.history = history
            return r
        raise requests.exceptions.TooManyRedirects(url)

    def head(self, url, **kw):
        return self.get(url, **kw)

    def close(self) -> None:
        pass
