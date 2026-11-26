"""Thin adapter between the website and the toolkit modules.

geo_audit (required), geo_seo (optional) and geo_ai_light (optional) are imported when first used.
A missing or broken optional module only hides its part of the report ("coming soon"), so the
site works today and picks the modules up automatically once they exist (restart the server).
Results are turned into plain JSON-able dicts here; web/report.py shapes them for the page."""

from __future__ import annotations

import dataclasses
import importlib
import inspect
import logging
import re
import time
from collections.abc import Mapping
from concurrent.futures import Executor

from .recording import RecordingSession

log = logging.getLogger("geo_web.engine")
_DEFAULT = object()
HEBREW = re.compile(r"[א-ת]")
BUSINESS_FIELDS = ("name", "name_he", "name_en", "domain", "category_he", "category_en", "city", "country", "phone",
                   "email", "profile")


class EngineError(RuntimeError):
    pass


def plain(obj, depth: int = 0):
    """Dataclasses, tuples, sets ... -> JSON-able dicts/lists. Unknown objects become strings."""
    if depth > 12:
        return None
    if obj is None or isinstance(obj, (bool, int, float, str)):
        return obj
    if dataclasses.is_dataclass(obj) and not isinstance(obj, type):
        return {f.name: plain(getattr(obj, f.name), depth + 1) for f in dataclasses.fields(obj)}
    if isinstance(obj, Mapping):
        return {str(k): plain(v, depth + 1) for k, v in obj.items()}
    if isinstance(obj, (list, tuple, set)):
        return [plain(v, depth + 1) for v in obj]
    return str(obj)[:300]          # e.g. a parsed page: never dump whole documents into the result


def accepts(fn, name: str) -> bool:
    try:
        params = inspect.signature(fn).parameters
    except (TypeError, ValueError):
        return False
    return name in params or any(p.kind is p.VAR_KEYWORD for p in params.values())


def call_flex(fn, *args, **kwargs):
    """Call fn with only the keyword arguments it accepts (modules may still be changing)."""
    return fn(*args, **{k: v for k, v in kwargs.items() if accepts(fn, k)})


class Engine:
    def __init__(self, settings, *, audit_mod=_DEFAULT, seo_mod=_DEFAULT, ai_mod=_DEFAULT):
        self.settings = settings
        self._mods = {"geo_audit": audit_mod, "geo_seo": seo_mod, "geo_ai_light": ai_mod}

    # ------------------------------------------------------------------ modules
    def module(self, name: str):
        mod = self._mods.get(name, _DEFAULT)
        if mod is _DEFAULT:
            try:
                mod = importlib.import_module(name)
            except Exception as exc:  # noqa: BLE001 - missing OR broken: degrade, don't crash
                if not isinstance(exc, ModuleNotFoundError):
                    log.warning("module %s failed to import: %s", name, exc)
                mod = None
            self._mods[name] = mod
        return mod

    def capabilities(self) -> dict:
        seo, ai = self.module("geo_seo"), self.module("geo_ai_light")
        return {"geo": self.module("geo_audit") is not None,
                "seo": bool(seo and (hasattr(seo, "seo_from_snapshot") or hasattr(seo, "seo_audit"))),
                "pagespeed": bool(seo and hasattr(seo, "fetch_pagespeed") and self.settings.run_pagespeed),
                "ai": bool(ai and hasattr(ai, "run_light_check"))}

    # -------------------------------------------------------------------- audit
    def run_audit(self, url: str, *, session, pagespeed_session=None, progress=lambda *a: None,
                  pool: Executor | None = None) -> dict:
        ga = self.module("geo_audit")
        if ga is None:
            raise EngineError("geo_audit is not available")
        caps = self.capabilities()
        seo = self.module("geo_seo") if caps["seo"] or caps["pagespeed"] else None
        rec = RecordingSession(session)
        ps_future = None
        if caps["pagespeed"] and pool is not None:
            progress("speed", "active")
            ps_future = pool.submit(call_flex, seo.fetch_pagespeed, url, strategy="mobile",
                                    key=self.settings.pagespeed_key or None,
                                    session=pagespeed_session or session)
        progress("fetch", "active")
        snap = ga.crawl(url, max_pages=self.settings.max_pages, session=rec)
        progress("fetch", "done")
        progress("geo", "active")
        geo = self._geo(ga, snap, url, rec)
        progress("geo", "done")
        pagespeed = self._wait_pagespeed(ps_future, session) if ps_future else None
        progress("speed", "done" if ps_future else "skipped")
        progress("seo", "active")
        seo_out = self._seo(seo, snap, url, rec, pagespeed) if caps["seo"] else {"available": False}
        progress("seo", "done")
        home = getattr(snap, "home", None)
        blocked = list(getattr(session, "blocked", []) or [])
        return {
            "version": 1, "requested_url": url, "url": geo.get("url") or url,
            "domain": geo.get("domain") or "", "scanned_at": time.strftime("%Y-%m-%d"),
            "business": self._business(ga, geo, snap),
            "site_lang": "he" if home is not None and len(HEBREW.findall(home.text[:5000])) > 40 else "en",
            "geo": geo, "seo": seo_out,
            "pagespeed": {"available": bool(ps_future), "data": pagespeed,
                          "has_key": bool(self.settings.pagespeed_key)},
            "modules": {**caps, "fixes": geo.get("has_fixes", False)},
            "blocked": bool(blocked) and home is None,
        }

    def _geo(self, ga, snap, url: str, rec) -> dict:
        fn = getattr(ga, "audit_from_snapshot", None) or getattr(ga, "audit_snapshot", None)
        if fn is not None:      # each page is parsed once: the checks read the crawl directly
            res = call_flex(fn, snap, max_pages=self.settings.max_pages)
        elif accepts(ga.audit, "snapshot"):
            res = ga.audit(url, snapshot=snap, max_pages=self.settings.max_pages)
        else:   # answered from the recording session: no second visit to the site
            res = ga.audit(url, session=rec, max_pages=self.settings.max_pages)
        d = plain(res) or {}
        d["has_fixes"] = "fixes" in d
        d["fixes"] = [f for f in (d.get("fixes") or []) if isinstance(f, dict)]
        d["checks"] = [c for c in (d.get("checks") or []) if isinstance(c, dict)]
        for drop in ("pages", "crawler_views"):            # bulky, not shown
            d.pop(drop, None)
        return d

    def _wait_pagespeed(self, fut, session):
        deadline = getattr(session, "deadline", None)
        wait = max(1.0, deadline - time.monotonic()) if deadline else 90.0
        try:
            return plain(fut.result(timeout=wait))
        except Exception as exc:  # noqa: BLE001
            log.info("PageSpeed failed: %s", exc)
            return {"error": type(exc).__name__}

    def _seo(self, seo, snap, url: str, rec, pagespeed) -> dict:
        by_lang = {}
        try:
            if hasattr(seo, "seo_from_snapshot"):
                fn, args = seo.seo_from_snapshot, (snap,)
                kw = {"pagespeed": pagespeed}
            else:
                fn, args = seo.seo_audit, (url,)
                kw = {"session": rec, "max_pages": self.settings.max_pages, "run_pagespeed": False}
            for lang in ("he", "en"):
                if not accepts(fn, "lang"):
                    by_lang["he"] = by_lang["en"] = plain(fn(*args, **kw))
                    break
                by_lang[lang] = plain(call_flex(fn, *args, lang=lang, **kw))
        except Exception as exc:  # noqa: BLE001 - a broken optional module mustn't sink the report
            log.exception("geo_seo failed")
            return {"available": True, "error": type(exc).__name__}
        return {"available": True, "by_lang": by_lang}

    def _business(self, ga, geo: dict, snap) -> dict:
        """geo_audit's business facts (name, category, city ...), cleaned up for storage."""
        b = geo.get("business") if isinstance(geo.get("business"), dict) else {}
        out = {k: str(b.get(k) or "")[:120] for k in BUSINESS_FIELDS}
        if not out["name"] and getattr(snap, "home", None) is not None and hasattr(ga, "guess_business_name"):
            try:
                out["name"] = (ga.guess_business_name(snap.home) or "")[:120]
            except Exception:  # noqa: BLE001
                pass
        for k in ("aliases", "products_he", "products_en"):
            out[k] = [str(a)[:80] for a in (b.get(k) or []) if isinstance(a, str) and a][:5]
        profile = geo.get("profile")
        profile = profile.get("id") if isinstance(profile, dict) else profile
        out["profile"] = out["profile"] or str(profile or "")
        out["domain"] = out["domain"] or str(geo.get("domain") or "")
        out["category"] = out["category_he"] if geo.get("language") == "he" else out["category_en"]
        return out

    # --------------------------------------------------------------- AI check
    def run_ai_check(self, result: dict, *, email: str, lang: str, budget=None) -> dict:
        ai = self.module("geo_ai_light")
        if ai is None or not hasattr(ai, "run_light_check"):
            raise EngineError("geo_ai_light is not available")
        b = result.get("business") or {}
        names = [b.get("name"), b.get("name_he"), b.get("name_en"), *(b.get("aliases") or [])]
        names = list(dict.fromkeys(str(n) for n in names if n)) or [result.get("domain") or b.get("domain")]
        business = {"name": names[0], "aliases": names[1:], "domain": result.get("domain") or b.get("domain"),
                    "category": b.get("category") or "", "category_he": b.get("category_he") or "",
                    "category_en": b.get("category_en") or "", "products_he": b.get("products_he") or [],
                    "products_en": b.get("products_en") or [], "city": b.get("city") or "",
                    "country": b.get("country") or ("IL" if result.get("site_lang") == "he" else ""),
                    "profile": b.get("profile") or "", "email": email}
        live = self.settings.ai_live
        # keys ALWAYS passed explicitly: keys=None would make the module read the environment.
        keys = dict(self.settings.ai_keys) if live else {}
        return plain(call_flex(ai.run_light_check, business, engines=tuple(self.settings.ai_engines),
                               keys=keys, demo=not live, lang=lang, budget=budget if live else None,
                               email=email))
