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
| T3 | Missing key when the server is run with `--require-api-key-secret` (or origin) | 400, `{error}` | P0 |
| T4 | tenant-A exceeds 5/min | 429 by request 6, `{error}` | P0 |
| T5 | **Tenant isolation**: once A is throttled, B still gets 200 | 200 | P0 |
| T6 | Spoofed `X-Forwarded-For` does not reset the anonymous limit | 429 persists (documents risk #6) | P1 |
| T7 | Per-key `char_limit`: payload over the limit | 400, `{error}` | P1 |
| T8 | Health and readiness: `GET /languages` 200 + schema, polled before the suite runs | gate | P0 |

Out of scope for 40 min: real multi-replica tests (documented in the brief instead).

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

## Architectural Brief

_TBD: production deployment risks, testability change, CI/CD, troubleshooting, execution proof._
