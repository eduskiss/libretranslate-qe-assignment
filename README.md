# LibreTranslate QE Assignment: Multi-Tenant Gateway Tests

> Status: **DONE**. Suite executed against a live instance: **13 passed, 5 xfailed (known findings), 0 failed**. See [Execution proof](#5-execution-proof).
>
> Quick start: `scripts\setup_env.ps1` → `pip install -r requirements.txt` → `pytest`. See [Setup & How to Run](#setup--how-to-run-phase-1).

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

## Risk register (prioritized, from a security and multi-tenancy review)

These are ranked by impact on a **multi-tenant gateway**. The small bugs (#5 dead `flood.report`, the 400-vs-403 inconsistency) rank below everything here.

| Sev | Risk | Evidence (`libretranslate/app.py`) | Covered by |
|---|---|---|---|
| **High** | **Authentication fails open:** `--api-keys` alone does not require a key. | `access_check`: `need_key` is set only by the origin/secret/fingerprint/under-attack flags. | T3 |
| **High** | **Tenant limits aren't enforced across workers or pods:** the in-memory limiter runs per process. | `Limiter(storage_uri=args.req_limit_storage)`, default `memory://`, with 4 gunicorn workers. | T4 + brief |
| **High** | **`/download_file` has no auth and isn't tied to a tenant.** Anyone with the URL can fetch another tenant's translated document. The files sit in each pod's `/tmp` for 30 minutes, so in Kubernetes a download routed to a different pod fails with a 500. | `download_file` has no `@access_check`. `get_upload_dir()` uses `tempfile.gettempdir()`. | **T9** + brief |
| **High** | **Unbounded file upload, charged only afterwards:** there's no `MAX_CONTENT_LENGTH`. The file is saved and fully translated **before** the cost is deducted, and `char_limit` isn't enforced for files, so a single request can tie up a worker or fill the disk. | `translate_file`: `file.save()`, then `req_cost` is set. `default_limits_deduct_when` runs after the request. | **T10** (small, capped) + brief |
| **High** | **API keys leak into telemetry and logs.** The raw `api_key` is a Prometheus label, and `/metrics` has no auth unless `--metrics-auth-token` is set. Keys are also accepted in the query string, so they end up in proxy access logs. | `measure_request` / `gauge_request` labels. `get_req_api_key` reads `request.values`. | brief |
| Med | `X-Forwarded-For` spoofing gets around the per-IP limits (`--trust-forwarded-for`). | `get_remote_address()` | T6 (optional) |
| Med | Internal exception text is returned to clients in 500 responses (information disclosure). | `abort(500, description=e)` | brief |
| Med | `/suggest` has no `@access_check` (it's off by default). Once enabled, unauthenticated users can write to the database. | `suggest()` | brief |
| Med | `/health` always returns `ok`. It's not a readiness signal, so pods without loaded models still get traffic. | `health()` | brief, readiness fixture |
| Low | The translation cache is checked **before** the `char_limit` check. A long text already cached for a higher-limit tenant is returned to a lower-limit tenant without the check. | `translate()`: `trans_cache.hit` comes before `char_limit` | brief |
| Low | Wildcard CORS with `Allow-Credentials` on every route. | `after_request` | brief |
| Low | Dead `flood.report` after `abort`. Inconsistent 400/403 for missing vs. invalid keys. | `access_check` | T2/T3 |

## Test matrix

Implemented: T1–T5, T4b, T7–T10. **Not implemented: T6.** It needs the server restarted with `--trust-forwarded-for`, so the brief covers it instead.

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
| T9 | **Cross-tenant file access:** tenant-A uploads a `.txt` with `/translate_file`, then `GET translatedFileUrl` with **no key** | Secure behaviour is 401/403. Current behaviour is 200, so the test is an xfail security finding. A random filename should give 404; it currently gives **500** (xfail). | **P0** |
| T10 | **File charging bypass:** upload a `.txt` about 10× larger than `char_limit` (500) | Secure behaviour is 400/413. Current behaviour is 200, so the test is an xfail finding. The payload is kept small so the test doesn't DoS the server. | P1 |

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

## Setup & How to Run (Phase 1)

**Environment used:** Windows 11 with Docker Desktop 4.102 (engine 29.10), the official `libretranslate/libretranslate:latest` image, and Python 3.14 with pytest.

**Prerequisites:** Docker, Python 3.11+, about 2 GB of disk for the image and models, and port 5000 free.

```powershell
# 1. Start LibreTranslate, wait for the models, create the tenant keys -> .env (gitignored)
powershell -ExecutionPolicy Bypass -File scripts\setup_env.ps1

# 2. Install the test dependencies
py -m venv .venv
.\.venv\Scripts\python -m pip install -r requirements.txt

# 3. Run the black-box suite
.\.venv\Scripts\python -m pytest -v
```

What `setup_env.ps1` does:
- Starts the container: `--load-only en,es --api-keys --req-limit 100 --char-limit 500`. It uses the named volumes `lt-models` (model cache) and `lt-db` (key database).
- **Initialization time:** it polls `GET /languages` until `en` and `es` are listed, with a 10-minute timeout. The first run downloads the models and takes several minutes. Later runs reuse the `lt-models` volume and start in seconds.
- Creates **random** keys with `ltmanage keys add`: tenant-A at 5 requests/min, tenant-B at 100 requests/min, plus one key that is issued and then revoked. It writes them to `.env`, which is gitignored, so **no credentials are committed**.

**Configuration for the tests:** env vars or `.env`: `LT_URL`, `LT_KEY_A`, `LT_KEY_B`, `LT_KEY_REVOKED`, `LT_WORKERS`. To point the suite at any other instance, set these variables. The tests use nothing but HTTP.

## Architectural Brief

### 1. Production deployment (Kubernetes, N replicas behind a load balancer)

| Area | Risk / failure mode | Safeguard |
|---|---|---|
| **Shared state: rate limits** | `--req-limit-storage` defaults to `memory://`. Counters are kept per worker process, and the image runs 4 gunicorn workers per pod. A tenant's effective limit is therefore about `limit × workers × pods`, and it changes as the HPA scales. | Set `--req-limit-storage redis://…` to a Redis shared by all pods (HA, with persistence off). Add a test that sends limit + 1 requests through the LB and asserts the 429 arrives on exactly request limit + 1. |
| **Shared state: flood ban and secrets** | `--shared-storage` also defaults to `memory://`. Bans are per pod, so a banned IP gets through on another pod. With `--require-api-key-secret`, each pod's scheduler rotates its own secret, so the frontend's secret is valid on one pod only. That gives intermittent 400s. | Point `--shared-storage` at the same Redis. Run the scheduler on one pod only (or use a leader lock). |
| **API-key enforcement** | (a) `--api-keys` on its own does **not** require a key. Anonymous calls fall back to the per-IP limit (fails open). (b) Keys live in a per-pod SQLite file (`db/api_keys.db`), so issuing or revoking a key reaches only one pod and the pods drift apart. (c) An invalid key returns 403 but a missing key returns 400, so the contract is inconsistent. | Require keys explicitly (`--require-api-key-origin`/`-secret`, or an auth check at the ingress/gateway). Use `--api-keys-remote` or a shared database as the single source of truth for keys. Add contract tests for 400/403/429. Alert on anonymous traffic share. |
| **Model initialization** | Models download and load at startup (several minutes). A pod that receives traffic before it is ready returns errors or timeouts. Downloading on every pod start also hits the network and the model index. | Pre-bake the models into the image, or mount them read-only from a PVC. Use a `startupProbe` with a generous budget and a `readinessProbe` that does a real tiny `/translate`, not just `/languages`. |
| **Request routing** | The per-IP fallback limit relies on the client IP. Behind an LB every request comes from the LB's IP (one shared bucket for all tenants), or, with `--trust-forwarded-for`, the client can spoof `X-Forwarded-For`. Long translations combined with LB or ingress timeouts lead to 502/504. | Trust `X-Forwarded-For` only from the ingress hop (the ingress overwrites the header rather than appending). Align the ingress, gunicorn `--timeout` and client timeouts. No sticky sessions should be needed once state is shared. |
| **File translation** | `/download_file` needs no key and isn't tied to a tenant. Files live in each pod's `/tmp`, so a download routed to another pod fails with a 500, and the files disappear when the pod restarts. Uploads have no size cap, and they're charged only after the translation has finished. | Put files in shared object storage with short-lived signed URLs bound to the tenant. Add `@access_check` and an ownership check to downloads. Set `MAX_CONTENT_LENGTH` and an ingress body-size limit. Check the size before saving and enforce `char_limit` on extracted text. Or disable it with `--disable-files-translation` if no tenant needs it. |
| **Secrets and telemetry hygiene** | Raw API keys appear as Prometheus labels, which leaks them and also causes a cardinality explosion. `/metrics` is open without `--metrics-auth-token`. Keys sent in the query string get logged. Exception text is returned in 500 responses. | Label metrics with a key hash or tenant ID. Require the metrics token, or expose `/metrics` only through a NetworkPolicy. Accept keys in the header/body only and redact them in ingress logs. Return generic 500 messages with a request ID. |
| **Resource contention** | Translation is CPU- and RAM-heavy. Each gunicorn worker loads its own copy of the models, so memory grows with the worker count. OOM kills and CPU throttling cause latency spikes, worker timeouts and 500s. One noisy tenant can starve the others. | Set CPU/memory requests equal to limits, size workers to the cores available, and use `--char-limit` and per-key `char_limit`. Run the HPA on CPU or in-flight requests. Load-test per tenant. Consider separate node pools or per-tier deployments for large tenants. |

### 2. Testability: the single code change

**Turn on rate-limit response headers** (`headers_enabled=True` on the Flask-Limiter instance in `app.py`), so every response carries `X-RateLimit-Limit`, `X-RateLimit-Remaining`, `X-RateLimit-Reset` and `Retry-After`.

Why this change:
- **Black-box observability:** at the moment the only signal is a 429 at some unknown point. With the headers, a test can assert that the limit **in force** is the tenant's (`Limit == 5` for tenant-A, `100` for tenant-B) from the very first request.
- **Deterministic, fast tests:** the test asserts that `Remaining` goes down by 1 per request. It no longer has to spam requests and guess. The header also exposes the per-worker and per-pod counter bug at once, because `Remaining` jumps around between requests.
- **Verifies the production fix:** the same assertion run through the LB proves the counters are shared across replicas after Redis is enabled.
- **Clients benefit too:** well-behaved clients can back off using `Retry-After`.
- Very low risk: a one-line change, and the library supports it already.

### 3. CI/CD: removing the 5-minute model download from PR builds

**Principle:** models are a slow-changing **dependency**, not part of each build. Build them once, version them, and reuse them. A PR build should only rebuild the thin app layer.

LibreTranslate already supports this. `docker/Dockerfile` has `ARG with_models` and `ARG models`, which run `scripts/install_models.py --load_only_lang_codes` at **build** time.

**Pipeline layout:**

```
(A) models-base pipeline: nightly, or when models.lock changes
    docker build -f docker/Dockerfile --build-arg with_models=true --build-arg models=en,es
      -> registry/lt-base:models-<hash(models.lock)>      (models baked into a layer)
    (full language set -> lt-base:models-full-<hash>, for nightly/release)

(B) PR pipeline: every push
    1. build:  FROM registry/lt-base:models-<hash>  + COPY app code only
               (BuildKit --cache-from registry; the models layer is never rebuilt)
    2. run:    service container; readiness gate polls /languages + 1 warm-up translate
               (seconds, not minutes, because nothing downloads at startup)
    3. test:   pytest black-box suite (this repo), JUnit report as a PR check
    4. gate:   fail on any failure or XPASS (a fixed finding must be turned into a regression test)

(C) nightly/release: full-model image, full language matrix, multi-replica tests (2 pods + Redis + LB)
```

**Key points:**
- **Cache key = a `models.lock` file** listing the languages and the Argos package versions. Models change only when that file changes. PRs never trigger a download. A model upgrade becomes its own reviewable PR.
- **Self-hosted or large runners:** the `lt-base` image stays in the local Docker cache, so the pull is close to zero. On hosted runners the registry pull of about 1–2 GB is still much faster and more reliable than downloading from the Argos index.
- **Fallback** if the base image can't change: cache `~/.local/share/argos-translate` and `~/.local/cache` with `actions/cache`, keyed on `hash(models.lock)`, then start with `--load-only en,es` and without `--update-models`.
- **No network dependency in PR builds:** the build shouldn't break when the Argos index is slow or down, which also makes it reproducible.
- The readiness gate (poll for one warm-up translation) stays in the suite, so a slow runner gives a clear "not ready" failure rather than random test failures.

### 4. Production troubleshooting: intermittent HTTP 500s while CI is green

"Intermittent" plus "CI green" points to something that differs between environments. **CI runs a single container with 2 languages and tiny payloads against memory storage. Production runs N pods with all languages, real payloads, file uploads, and concurrency.** The bug most likely sits in that gap.

**Suspects specific to this codebase, from our own review:**
- **`/translate_file` → `/download_file` routed to a different pod.** The file sits in the first pod's `/tmp`, so the other pod raises an unhandled `FileNotFoundError`, which returns a **500**. That's exactly "intermittent" (it depends on LB routing), and **impossible to see in single-container CI.** T9 already showed that a missing file gives a 500.
- **Worker OOM or timeout:** large texts or files, since there's no upload cap, or many workers each loading the models. The 500 comes from gunicorn killing a worker in the middle of a request.
- **A pod that missed or failed its model load:** `/health` is static, so the pod gets traffic anyway and translation raises `Cannot translate text: …` (a 500).

**Telemetry and logs to check first, in order:**

1. **Error rate by pod/replica** (ingress and LB metrics, plus `--metrics` Prometheus `libretranslate_http_request_duration_seconds{status="500"}`). If the 500s come from one pod, suspect a bad node, an OOM, or a pod that missed its model load.
2. **Pod events and restarts:** `kubectl get events`, `OOMKilled`, liveness-probe failures, CPU throttling (`container_cpu_cfs_throttled_*`).
3. **Gunicorn and app logs:** `WORKER TIMEOUT`, `Booting worker` (restarts), tracebacks containing `FileNotFoundError` or `Cannot translate text`. Split 500s by **route**: `/download_file` versus `/translate`. LibreTranslate doesn't log a request ID, so correlate through the ingress request ID (`X-Request-ID`) and timestamps. Adding a request ID is a quick follow-up.
4. **Request attributes of the failing calls:** payload size, language pair, file uploads and `api_key` label. Look for real-user patterns that CI never sends (large texts, rare pairs, unloaded models).
5. **Dependencies and shared state:** Redis or key-database latency and connection errors, disk-full on model or db volumes.
6. **Change correlation:** recent deploys, config or flag drift between pods, model index updates.

Then add a regression test for whatever caused it, so CI covers that case.

### 5. Execution proof

Full output: [`docs/execution-proof.txt`](docs/execution-proof.txt). This was a clean run with freshly generated keys, against `libretranslate/libretranslate@sha256:ebb53bc4…`, on 2026-12-11.

```
tests/test_gateway.py::test_t8_languages_contract PASSED
tests/test_gateway.py::test_t8_health_contract PASSED
tests/test_gateway.py::test_t1_valid_key_translates PASSED
tests/test_gateway.py::test_t2_invalid_or_revoked_key_rejected[revoked] PASSED
tests/test_gateway.py::test_t2_invalid_or_revoked_key_rejected[unknown] PASSED
tests/test_gateway.py::test_t3_missing_key_rejected XFAIL (SECURITY ...)
WARNING  lt-qe:test_gateway.py:72 tenant-A limit=5/min, workers=4 -> first 429 at request #8; statuses=[200, 200, 200, 200, 200, 200, 200, 429]
tests/test_gateway.py::test_t4_tenant_limit_enforced PASSED
tests/test_gateway.py::test_t4b_tenant_limit_is_exact XFAIL (RISK: i...)
tests/test_gateway.py::test_t5_tenant_isolation PASSED
tests/test_gateway.py::test_t7_char_limit_boundary_accepted PASSED
tests/test_gateway.py::test_t7_char_limit_exceeded_rejected PASSED
tests/test_gateway.py::test_t7_missing_required_param_rejected[q|source|target] PASSED (x3)
tests/test_gateway.py::test_t9_owner_can_download PASSED
tests/test_gateway.py::test_t9_download_requires_api_key XFAIL (SECU...)
tests/test_gateway.py::test_t9_unknown_file_returns_404 XFAIL (BUG: ...)
tests/test_gateway.py::test_t10_file_over_char_limit_rejected XFAIL
======================== 13 passed, 5 xfailed in 5.95s ========================
```

**How to read the xfails:** each one is written as the *secure* expectation and marked `xfail(strict=True)`. Today they document the findings. Once fixed, they turn into XPASS, which fails the build, and that's the cue to flip them into regular regression tests. I confirmed each one fails for the intended reason by running with `--runxfail`:

| Test | Secure expectation | Actual |
|---|---|---|
| T3 missing key | 400/401/403 | **200** (anonymous translation allowed) |
| T4b exact limit | 429 on request 6 | 429 on **request 8** (per-worker counters) |
| T9 download without key | 401/403 | **200** (another tenant's file downloaded) |
| T9 unknown file | 404 | **500** |
| T10 file about 10× over `char_limit` | 400/413 | **200** |

### Why the findings are not fixed here, and how to fix them

**Scope:** this repo is a **black-box test suite** for the upstream LibreTranslate the team is adopting. The defects are in the product's code or deployment config, not in the tests. Patching the server under test would make the suite describe a product that doesn't exist. The QE deliverable is to make each risk **visible, reproducible and gated**. The strict xfails do that: when someone ships a fix, the build fails until the xfail becomes a regular regression test.

| Finding | Root cause | Remediation | Type | Owner |
|---|---|---|---|---|
| T3: anonymous request returns 200 | `--api-keys` doesn't make keys mandatory | Start with `--require-api-key-origin` / `--require-api-key-secret`, or enforce keys at the ingress/API gateway | **Config** | Platform/deployment |
| T4b: 429 on request 8, not 6 | `memory://` limiter, counters per worker and per pod | `--req-limit-storage redis://…` plus `--shared-storage` on the same HA Redis | **Config + infra** | Platform |
| T9: download without a key returns 200 | `/download_file` has no `@access_check` and no ownership check | Add the access check, bind each file to its tenant (or use short-lived signed URLs), move files to shared object storage | **Code** | App/upstream |
| T9: unknown file returns 500 | Unhandled `FileNotFoundError` | Return 404 when the file doesn't exist | **Code** (small) | App/upstream |
| T10: oversized upload accepted | No `MAX_CONTENT_LENGTH`; `char_limit` not applied to files; cost charged after the request | Set an upload cap (app and ingress), check the size before saving, enforce `char_limit` on extracted text | **Code + config** | App/upstream + platform |

**Verifying the fixes:** the config fixes (T3, T4b) can be proven without touching any code. Run the same suite against an instance started with `--require-api-key-secret` and a Redis-backed limiter. T3 and T4b should then XPASS, which turns the build red on purpose until those tests are promoted to regular regression tests. The code fixes would go upstream through a manually written PR, following the LibreTranslate contribution policy.

## Submission checklist

- [x] Private GitHub repo with ≥3 incremental commits (plan → brief → risk review → env → tests → proof)
- [x] No API keys or credentials committed (keys are random per run, in gitignored `.env`; the proof file was checked for key values)
- [x] Test script executed against a running instance, with the output in `docs/execution-proof.txt`
- [ ] Public link to the raw AI chat session (export it from Claude Code yourself)
