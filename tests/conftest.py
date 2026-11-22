"""Shared test setup. Every test runs offline: no API keys, no network, no money spent."""

import json
import sys
from pathlib import Path

import pytest
import requests

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

FIXTURES = ROOT / "tests" / "fixtures" / "visibility"
KEY_VARS = ("OPENAI_API_KEY", "ANTHROPIC_API_KEY", "GEMINI_API_KEY", "PERPLEXITY_API_KEY")


@pytest.fixture(autouse=True)
def offline(monkeypatch):
    """Remove any real API keys from the environment and block real HTTP calls.

    Blocked calls are recorded and fail the test afterwards, because the code under test
    catches per-answer exceptions (a raise alone could be swallowed as a failed answer)."""
    for var in KEY_VARS:
        monkeypatch.delenv(var, raising=False)
    attempts = []

    def blocked(*args, **kwargs):
        attempts.append(args[:1])
        raise RuntimeError("network access attempted in an offline test")

    for name in ("post", "get", "head", "request"):
        monkeypatch.setattr(requests, name, blocked)
    yield attempts
    assert not attempts, f"test tried to reach the network: {attempts}"


@pytest.fixture
def load():
    """load(engine, name) -> a JSON response fixture from tests/fixtures/visibility/<engine>/<name>.json."""
    def _load(engine: str, name: str) -> dict:
        return json.loads((FIXTURES / engine / f"{name}.json").read_text(encoding="utf-8"))
    return _load
