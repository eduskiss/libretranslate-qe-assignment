"""Black-box tests: API-key enforcement, per-tenant limits, payload boundaries, file access.

Assertions are on HTTP status codes and JSON schemas only, never on translated text.
Known security gaps are written as the *secure* expectation and marked xfail(strict=True):
they show up as XFAIL today, and turn into a hard failure (XPASS) once fixed, which
prompts us to flip them into regular regression tests.
"""
import logging
import uuid

import pytest
from jsonschema import validate

from schemas import ERROR, HEALTH, LANGUAGES, TRANSLATE_FILE_OK, TRANSLATE_OK

log = logging.getLogger("lt-qe")


def assert_error(resp, *statuses):
    assert resp.status_code in statuses, f"expected {statuses}, got {resp.status_code}: {resp.text[:200]}"
    validate(resp.json(), ERROR)


# ---------- T8: health / readiness contract ----------

def test_t8_languages_contract(api):
    r = api.get("/languages")
    assert r.status_code == 200
    validate(r.json(), LANGUAGES)


def test_t8_health_contract(api):
    r = api.get("/health")
    assert r.status_code == 200
    validate(r.json(), HEALTH)


# ---------- T1-T3: API-key enforcement ----------

def test_t1_valid_key_translates(api, cfg):
    r = api.translate(api_key=cfg.key_b)
    assert r.status_code == 200
    validate(r.json(), TRANSLATE_OK)


@pytest.mark.parametrize("key_name", ["revoked", "unknown"])
def test_t2_invalid_or_revoked_key_rejected(api, cfg, key_name):
    key = cfg.key_revoked if key_name == "revoked" else f"not-a-key-{uuid.uuid4()}"
    assert_error(api.translate(api_key=key), 403)


@pytest.mark.xfail(strict=True, reason="SECURITY FINDING: --api-keys does not require a key; "
                   "anonymous requests fall back to the per-IP limit (fail-open)")
def test_t3_missing_key_rejected(api):
    assert_error(api.translate(api_key=None), 400, 401, 403)


# ---------- T4-T5: per-tenant rate limits & isolation ----------

@pytest.fixture(scope="module")
def tenant_a_throttled(api, cfg):
    """Drive tenant-A past its limit. Counters are per gunicorn worker (memory:// storage),
    so the 429 can arrive anywhere up to limit * workers + 1."""
    max_requests = cfg.tenant_a_limit * cfg.workers + 5
    statuses, first_429, body_429 = [], None, None
    for i in range(1, max_requests + 1):
        r = api.translate(q="hi", api_key=cfg.key_a)
        statuses.append(r.status_code)
        if r.status_code == 429:
            first_429, body_429 = i, r
            break
    log.warning("tenant-A limit=%s/min, workers=%s -> first 429 at request #%s; statuses=%s",
                cfg.tenant_a_limit, cfg.workers, first_429, statuses)
    return {"first_429": first_429, "resp": body_429, "statuses": statuses}


def test_t4_tenant_limit_enforced(tenant_a_throttled, cfg):
    first = tenant_a_throttled["first_429"]
    assert first is not None, f"no 429 within {cfg.tenant_a_limit * cfg.workers + 5} requests"
    assert first > cfg.tenant_a_limit, "throttled before the tenant's allowance was used"
    assert set(tenant_a_throttled["statuses"][:-1]) == {200}
    assert_error(tenant_a_throttled["resp"], 429)


@pytest.mark.xfail(strict=False, reason="RISK: in-memory limiter counts per worker/pod; the effective "
                   "limit is up to limit x workers x replicas (passes only by luck of routing)")
def test_t4b_tenant_limit_is_exact(tenant_a_throttled, cfg):
    assert tenant_a_throttled["first_429"] == cfg.tenant_a_limit + 1


def test_t5_tenant_isolation(tenant_a_throttled, api, cfg):
    assert tenant_a_throttled["first_429"] is not None, "precondition: tenant-A must be throttled"
    r = api.translate(api_key=cfg.key_b)
    assert r.status_code == 200, "tenant-B must not be affected by tenant-A's throttling"
    validate(r.json(), TRANSLATE_OK)


# ---------- T7: payload boundary validation ----------

def test_t7_char_limit_boundary_accepted(api, cfg):
    r = api.translate(q="a" * cfg.char_limit, api_key=cfg.key_b)
    assert r.status_code == 200
    validate(r.json(), TRANSLATE_OK)


def test_t7_char_limit_exceeded_rejected(api, cfg):
    assert_error(api.translate(q="a" * (cfg.char_limit + 1), api_key=cfg.key_b), 400)


@pytest.mark.parametrize("missing", ["q", "source", "target"])
def test_t7_missing_required_param_rejected(api, cfg, missing):
    body = {"q": "hello", "source": "en", "target": "es", "api_key": cfg.key_b}
    body.pop(missing)
    assert_error(api.post_json("/translate", body), 400)


# ---------- T9-T10: file translation (cross-tenant access, upload limits) ----------

@pytest.fixture(scope="module")
def tenant_b_file_url(api, cfg):
    r = api.translate_file(b"Confidential tenant-B document.", api_key=cfg.key_b)
    if r.status_code == 403 and "disabled" in r.text:
        pytest.skip("file translation disabled on this instance")
    assert r.status_code == 200, r.text[:200]
    validate(r.json(), TRANSLATE_FILE_OK)
    return r.json()["translatedFileUrl"]


def test_t9_owner_can_download(api, tenant_b_file_url):
    assert api.get(tenant_b_file_url).status_code == 200


@pytest.mark.xfail(strict=True, reason="SECURITY FINDING: /download_file has no access_check; "
                   "anyone holding the URL can fetch another tenant's document without a key")
def test_t9_download_requires_api_key(api, tenant_b_file_url):
    r = api.get(tenant_b_file_url)  # no api_key at all
    assert r.status_code in (401, 403)


@pytest.mark.xfail(strict=True, reason="BUG: unknown filename -> unhandled FileNotFoundError (500) "
                   "instead of 404")
def test_t9_unknown_file_returns_404(api):
    r = api.get(f"/download_file/{uuid.uuid4()}.txt")
    assert r.status_code == 404


@pytest.mark.xfail(strict=True, reason="SECURITY FINDING: char_limit is not enforced on uploaded files; "
                   "the file is saved and translated before cost is charged")
def test_t10_file_over_char_limit_rejected(api, cfg):
    content = ("Hello world. " * ((cfg.char_limit * 10) // 13 + 1)).encode()  # ~10x char_limit
    r = api.translate_file(content, api_key=cfg.key_b)
    assert r.status_code in (400, 413)
