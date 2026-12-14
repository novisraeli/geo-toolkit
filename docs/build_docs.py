"""Regenerate the API docs files from the code (offline, free):

    docs/openapi.json                 the OpenAPI schema of /api/v1 (tests fail when it's out of date)
    docs/example-analysis.he.json     a finished analysis of the bundled sample bakery (web/demo_site/),
    docs/example-analysis.en.json     with the AI presence check and the AI plan in demo mode
    docs/example-analysis.he.md       the same analyses as Markdown for AI agents (web/export_md.py,
    docs/example-analysis.en.md       what GET /api/v1/analyses/{id}?format=md returns)

Run from the repo root:   .venv\\Scripts\\python.exe docs/build_docs.py   (add --openapi-only to skip the example)
"""

from __future__ import annotations

import json
import sys
import tempfile
import time
import warnings
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
DOCS = ROOT / "docs"
sys.path.insert(0, str(ROOT))
warnings.filterwarnings("ignore", message=".*httpx.*")

EXAMPLE_ID = "exampleBakery01"
EXAMPLE_TIME = "2026-11-29T09:00:00Z"


def write_json(path: Path, data) -> None:
    path.write_text(json.dumps(data, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")


def openapi_schema() -> dict:
    from web.app import create_app
    from web.config import Settings
    with tempfile.TemporaryDirectory() as tmp:
        app = create_app(Settings(data_dir=Path(tmp), demo_site=True))
        return app.openapi()


def example_analyses() -> dict[str, dict]:
    """Real offline runs through the v1 API on the demo site, one per language (the AI questions and the
    plan are written in the language an analysis is created with)."""
    from fastapi.testclient import TestClient

    from web.app import create_app
    from web.config import Settings
    out = {}
    with tempfile.TemporaryDirectory() as tmp:
        settings = Settings(data_dir=Path(tmp), demo_site=True, ai_mode="demo", ai_plan_mode="demo")
        with TestClient(create_app(settings)) as client:
            for lang in ("he", "en"):
                r = client.post("/api/v1/analyses", json={"url": "https://demo-bakery.co.il/", "lang": lang,
                                                          "email": "owner@example.co.il", "consent": True})
                r.raise_for_status()
                url = r.json()["status_url"]
                for _ in range(600):
                    if client.get(url).json()["status"] in ("done", "error"):
                        break
                    time.sleep(0.05)
                out[lang] = client.get(url).json()
    for a in out.values():
        if a["status"] != "done":
            raise SystemExit(f"the example run ended with status {a['status']}")
        a.update(id=EXAMPLE_ID, created_at=EXAMPLE_TIME, updated_at=EXAMPLE_TIME)
    return out


def main(argv: list[str]) -> None:
    DOCS.mkdir(exist_ok=True)
    write_json(DOCS / "openapi.json", openapi_schema())
    print("wrote docs/openapi.json")
    if "--openapi-only" not in argv:
        from web.export_md import render_markdown
        for lang, data in example_analyses().items():
            write_json(DOCS / f"example-analysis.{lang}.json", data)
            print(f"wrote docs/example-analysis.{lang}.json ({len(data['insights'])} insights)")
            (DOCS / f"example-analysis.{lang}.md").write_text(render_markdown(data), encoding="utf-8", newline="\n")
            print(f"wrote docs/example-analysis.{lang}.md")


if __name__ == "__main__":
    main(sys.argv[1:])
