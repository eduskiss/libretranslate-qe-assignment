# LibreTranslate QE Assignment: Multi-Tenant Gateway Tests

> Status: **PLAN**. Strategy still to be agreed. Sections marked _TBD_ get filled in as we go.

## Goal (40 min time-box)

Black-box HTTP tests against a running LibreTranslate instance that cover a **critical enterprise gap**:
**API-key enforcement and per-tenant rate limits**. The assertions check status codes and JSON schemas only, never translated text.

## Why this area (what the code shows)

Notes from reading `libretranslate/app.py` (`access_check`, `Limiter` setup) and `default_values.py`:

| # | Observation | Risk for a multi-tenant gateway |
|---|---|---|
| 1 | With `--api-keys` on, a request **without** a key still succeeds unless `--require-api-key-origin`/`-secret`/`-fingerprint` is also set. It falls back to the IP-based default limit. | "Keys enabled" does not mean "keys required". The gateway fails open for anonymous callers. |
| 2 | An invalid key gets **403 "Invalid API key"**. A missing key (when required) gets **400**. | The contract is inconsistent and clients can't easily tell an auth failure from a bad request. Tests should pin this behaviour down. |
| 3 | The limiter keys on the API key and falls back to the client IP. `--req-limit-storage` defaults to `memory://`. | Every replica counts separately. Behind a load balancer with N pods, a tenant effectively gets **N × its limit**. |
| 4 | API keys live in a **local SQLite file** (`db/api_keys.db`) unless `--api-keys-remote` is used. | Keys can drift between pods: a key revoked on one pod can still work on another. |
| 5 | `flood.report(...)` comes right after `abort(400)` in `access_check`, so it never runs. | Repeated keyless abuse never counts toward the flood ban. |
| 6 | With `--trust-forwarded-for`, the client IP comes from the first `X-Forwarded-For` value, which the client controls. | Anonymous callers can dodge IP-based limits by spoofing that header. |

## Proposed test matrix (pick together)

Tenants: `tenant-A` (limit 5 req/min), `tenant-B` (limit 100 req/min), plus anonymous callers.

| ID | Test | Expected | Priority |
|---|---|---|---|
| T1 | Valid key → `POST /translate` | 200, schema `{translatedText: str}` | P0 |
| T2 | Invalid/revoked key | 403, schema `{error: str}` | P0 |
| T3 | Missing key, server started with only `--api-keys` | **Documents the fail-open behaviour (risk #1):** the anonymous request returns 200. The test is marked xfail and labelled as a security finding. | P0 |
| T4 | tenant-A sends requests past its 5/min limit | A 429 with `{error}` shows up **within 5 × workers + 5 requests**. The test logs which request number got the first 429. | P0 |
| T5 | **Tenant isolation**: once A is throttled, B still gets 200 | 200 | P0 |
| T6 | Spoofed `X-Forwarded-For` does not reset the anonymous limit | 429 persists (documents risk #6) | P1 |
| T7 | Per-key `char_limit`: payload over the limit | 400, `{error}` | P1 |
| T8 | Health and readiness: `GET /languages` 200 + schema, polled before the suite runs | gate | P0 |

Out of scope for 40 min: real multi-replica tests (documented in the brief instead).

**Finding while setting up:** the official image runs **4 gunicorn workers**, and the rate-limit counters are kept in memory by default. Each worker therefore counts separately, so a single container already shows the "N replicas means N × limit" problem. T4 is tolerant on purpose, and the request number of the first 429 serves as evidence. The fix is `--req-limit-storage redis://...` (shared storage). An optional follow-up is to rerun T4 with Redis and show that the 429 comes exactly on request 6.

**Black-box boundary:** the tests use only HTTP (`requests`) against `LT_URL`. They don't import LibreTranslate code or touch its database. Creating keys with `ltmanage keys add` (through `docker exec`) is part of the **environment setup**, not of the tests. The keys are passed to the tests as env vars. I read the source only to choose the risks to test.

## Tooling (proposal)

- **Env:** Docker, `libretranslate/libretranslate` image, `--load-only en,es` (smaller model download), `--api-keys --req-limit 100`. Keys are created with `ltmanage keys add` via `docker exec`. No keys get committed; they're generated at runtime.
- **Tests:** Python + `pytest` + `requests` + `jsonschema`. The base URL and keys come from env vars, so the tests stay decoupled from the server.
- **Init handling:** a session fixture polls `/languages` and runs one warm-up translate with a timeout of about 5 min before any test runs.

## Timeline

| Min | Step | Commit |
|---|---|---|
| 0–5 | Plan (this file), start container in background | #1 plan |
| 5–20 | Env script + pytest suite (T1–T5, T8) | #2 tests |
| 20–28 | Run, fix, capture output → `docs/execution-proof.txt` | #3 proof |
| 28–38 | Architectural brief (below) | #4 brief |
| 38–40 | Push, sanity check | |

## Setup & How to Run (Phase 1). _TBD: fill in with the exact commands_

- **Prerequisites:** Docker, Python 3.11+, about 2 GB of disk for the image and models.
- **Start:** `docker run -d --name lt-qe -p 5000:5000 -v lt-models:/home/libretranslate/.local -v lt-db:/app/db libretranslate/libretranslate --load-only en,es --api-keys --req-limit 100 --char-limit 500`
- **Keys:** `scripts/setup_keys` runs `docker exec lt-qe ltmanage keys add 5` (tenant-A) and `... add 100` (tenant-B), then exports `LT_KEY_A`/`LT_KEY_B`. The keys are never committed (`.gitignore` covers `.env`).
- **Run:** `pip install -r requirements.txt` then `pytest -v`
- **Init time:** the first startup downloads the models (several minutes). The `lt-models` volume keeps them for later runs. The test fixture waits for readiness before any test runs.

## Architectural Brief. _TBD_

- **Production deployment (K8s, N replicas):** shared state (rate-limit storage, the per-pod SQLite key database), API-key and rate-limit enforcement across pods, model initialization (readiness and startup probes, cold start), request routing (LB stickiness, X-Forwarded-For trust), resource contention (CPU/RAM per translation, worker count, HPA). For each: the risk, then the safeguard.
- **Testability:** the single code change we'd make (candidate: a `/health/ready` endpoint plus rate-limit headers `X-RateLimit-Remaining`, or an injectable clock/limiter storage).
- **CI/CD:** a pre-baked image with the models included, or a cached models volume, so PR builds skip the 5-minute download.
- **Troubleshooting intermittent 500s while CI is green:** the telemetry and logs we'd check first.
- **Execution proof:** the pytest output, pasted or linked from `docs/execution-proof.txt`.

## Submission checklist

- [ ] Private GitHub repo with ≥3 incremental commits
- [ ] No API keys or credentials committed
- [ ] Public link to the raw AI chat session (export it from Claude Code yourself)
