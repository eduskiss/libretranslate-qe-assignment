"""Shared config and fixtures. Black-box only: everything goes over HTTP to LT_URL."""
import os
import time
from pathlib import Path

import pytest
import requests
from dotenv import load_dotenv

load_dotenv(Path(__file__).resolve().parent.parent / ".env")

READY_TIMEOUT_S = int(os.getenv("LT_READY_TIMEOUT", "600"))  # first model load can take minutes
HTTP_TIMEOUT_S = 120


class Config:
    url = os.getenv("LT_URL", "http://localhost:5000").rstrip("/")
    key_a = os.getenv("LT_KEY_A")          # tenant-A, 5 req/min
    key_b = os.getenv("LT_KEY_B")          # tenant-B, 100 req/min
    key_revoked = os.getenv("LT_KEY_REVOKED")
    tenant_a_limit = int(os.getenv("LT_TENANT_A_LIMIT", "5"))
    workers = int(os.getenv("LT_WORKERS", "4"))  # gunicorn workers in the official image
    char_limit = int(os.getenv("LT_CHAR_LIMIT", "500"))


@pytest.fixture(scope="session")
def cfg():
    missing = [n for n in ("key_a", "key_b", "key_revoked") if not getattr(Config, n)]
    if missing:
        pytest.exit(f"Missing keys {missing}: run scripts/setup_env.ps1 or set LT_KEY_* env vars", 2)
    return Config


@pytest.fixture(scope="session")
def api(cfg):
    """Thin HTTP client bound to the target instance."""
    s = requests.Session()

    class Api:
        def translate(self, q="hello", api_key=None, source="en", target="es", **extra):
            body = {"q": q, "source": source, "target": target, "format": "text", **extra}
            if api_key is not None:
                body["api_key"] = api_key
            return s.post(f"{cfg.url}/translate", json=body, timeout=HTTP_TIMEOUT_S)

        def translate_file(self, content: bytes, api_key, filename="doc.txt"):
            data = {"source": "en", "target": "es", "api_key": api_key}
            files = {"file": (filename, content, "text/plain")}
            return s.post(f"{cfg.url}/translate_file", data=data, files=files, timeout=HTTP_TIMEOUT_S * 3)

        def post_json(self, path, body):
            return s.post(f"{cfg.url}{path}", json=body, timeout=HTTP_TIMEOUT_S)

        def get(self, path_or_url, **kw):
            url = path_or_url if path_or_url.startswith("http") else f"{cfg.url}{path_or_url}"
            return s.get(url, timeout=HTTP_TIMEOUT_S, **kw)

    return Api()


@pytest.fixture(scope="session", autouse=True)
def wait_until_ready(cfg, api):
    """Readiness gate: models listed AND one real translation succeeds (absorbs cold start)."""
    deadline = time.monotonic() + READY_TIMEOUT_S
    last = None
    while time.monotonic() < deadline:
        try:
            langs = api.get("/languages")
            codes = {l["code"] for l in langs.json()} if langs.ok else set()
            if {"en", "es"} <= codes:
                warm = api.translate("warm up", api_key=cfg.key_b)
                if warm.status_code == 200:
                    return
                last = f"warm-up translate -> {warm.status_code}"
            else:
                last = f"/languages -> {langs.status_code} {sorted(codes)}"
        except requests.RequestException as e:
            last = repr(e)
        time.sleep(5)
    pytest.exit(f"LibreTranslate not ready after {READY_TIMEOUT_S}s: {last}", 2)
