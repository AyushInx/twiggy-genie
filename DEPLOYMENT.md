# Deployment and competition submission

## Live Production Deployment (Railway)

- **Frontend URL:** https://twiggy-genie-production-5ec94464.up.railway.app
- **Remote MCP Endpoint (Streamable HTTP):** `https://twiggy-genie-production-5ec94464.up.railway.app/mcp`
- **Health Check:** https://twiggy-genie-production-5ec94464.up.railway.app/healthz
- **Plan:** Railway 30-day free trial (`$5` credit, no credit card attached; note trial expires after 30 days or credit exhaustion)
- **Persistence:** Railway volume mounted at `/data` (`TWIGGY_DB=/data/twiggy.db`); account, order lifecycle, group basket, and `my usual` order history verified surviving container restarts.
- **Volume Permission Tradeoff:** `RAILWAY_RUN_UID=0` is set solely so `entrypoint.py` can `chown /data` to `10001:10001` on boot before dropping privileges via `setgroups`/`setgid`/`setuid` and executing `serve.py` as non-root `twiggy` (UID `10001`).
- **Verified Checks:** `GET /` (`200`), `GET /healthz` (`120` restaurants, `3000` dishes), unauthenticated `POST /mcp` (`401`), `smoke_remote.py` passed, remote MCP Inspector CLI `2.21.0` (`19/19` typed tools, `get_menu R001` safe filtering), NDJSON streaming chat (`openai/gpt-oss-20b`), SSE order tracking, and two-browser public-domain group invitation link.

The project is a single FastAPI process serving the UI, authenticated Streamable HTTP MCP endpoint and simulated commerce backend. A single service is sufficient. A public HTTPS URL and a writable persistent disk are needed for a durable multi-device demo. The original dataset is bundled and the SQLite schema is initialized on startup. Do not upload local databases, credentials or bearer tokens.

## 1. Repository

Create a new public GitHub repository after the problem brief unlocked, as required by the challenge. From the project folder review git status and git diff --cached before publishing. The .gitignore excludes databases, local environments, secret files, archives and logs. Keep your actual offline and live evaluation report files that contain only synthetic test data. Review them and all other files for secrets before git add/commit. Do not force-push over an existing repository.

Recommended repository contents include README.md, ARCHITECTURE.md, DEPLOYMENT.md, the source, original dataset, Dockerfile, CI workflow, tests and honest evaluation JSON files.

## 2. Host configuration

Deploy the Dockerfile from that repository on a host that provides a public HTTPS domain and persistent storage. Choose one instance, one worker. The hosting platform must set PORT or use the default 8080. Attach a writable persistent directory at /data (container UID 10001) and set the following environment variables in the hosting dashboard.

| Key | Value |
|---|---|
| PUBLIC_HOST | Your assigned hostname without https:// or path |
| PUBLIC_DEMO | 1 |
| TWIGGY_DB | /data/twiggy.db |
| GROQ_API_KEY | Your private provider key stored as a secret |
| MODEL_MAX_CALLS_PER_HOUR | 180 (adjust to your quota and cost tolerance) |

The startup command is `python entrypoint.py` (which immediately executes `serve.py`). `Dockerfile` keeps `USER twiggy` (UID `10001`) by default. On platforms like Railway that mount persistent `/data` volumes owned by `root`, set `RAILWAY_RUN_UID=0` so `entrypoint.py` starts as root solely to `chown` `/data` and its SQLite files to `10001:10001`, then immediately drops privileges via `setgroups`/`setgid`/`setuid` before calling `os.execvp` on `serve.py` (tradeoff: brief root initialization on container boot while retaining non-root UID `10001` application execution). The application listens on `0.0.0.0` and uses a trusted loopback URL for MCP calls. The hosting provider terminates HTTPS. Do not use the public URL for internal MCP traffic. Keep any model quota/billing limit enabled at the provider. The process-level hourly planner cap resets on process restart. The public demo has basic per-client-IP token/signup/login/chat rate limits and a 64 KiB JSON body limit. These are lightweight safeguards; a full public commerce service would need distributed rate limiting, account cleanup, observability and payment security. Configure the hosting proxy to convey the client IP securely; do not trust arbitrary forwarded headers.

Health check /healthz should return status ok, restaurants 120, dishes 3000. No provider request is needed for health. If the provider quota is exhausted the hosted app stays available and labels local fallback. Test live model performance separately. A free service without persistent storage can lose carts, users and memory during restarts; use persistent storage for the submitted app or explicitly document that limitation. Any paid hosting or account changes need your approval.

Local container smoke test if Docker is installed:

    docker build -t twiggy-genie .
    docker volume create twiggy-data
    docker run --rm -p 8080:8080 -e PUBLIC_HOST=localhost -v twiggy-data:/data twiggy-genie

The source entry point was tested locally. A container image has not been built in the current environment.

## 3. Public smoke test

Run from a separate computer after deployment (PowerShell):

    $env:BASE_URL = "https://YOUR-HOSTNAME"
    .\.venv\Scripts\python.exe smoke_remote.py

It gets an eval token, connects using the official SDK, lists tools, checks an allergen rejection and executes simulated preview, placement and cancellation. Verify signup, chat, model trace, group invitation from a second device, voice availability, and persistence after a restart. Use synthetic test profiles.

For Inspector, see https://modelcontextprotocol.io/docs/tools/inspector. Tested locally with Inspector CLI 2.21.0, requiring a compatible Node version. Mint a fresh synthetic token and use it only locally:

    $body = '{"diet":"veg","city":"Bengaluru","allergens":["peanut"],"budget":500}'
    $session = Invoke-RestMethod -Uri "$env:BASE_URL/api/eval/token" -Method Post -ContentType "application/json" -Body $body
    npx --yes @modelcontextprotocol/inspector@2.21.0 --cli "$env:BASE_URL/mcp" --transport http --header "Authorization: Bearer $($session.token)" --method tools/list --format json
    npx --yes @modelcontextprotocol/inspector@2.21.0 --cli "$env:BASE_URL/mcp" --transport http --header "Authorization: Bearer $($session.token)" --method tools/call --tool-name get_menu --tool-arg restaurant_id=R001 --format json

Alternatively use the Inspector GUI, select Streamable HTTP, provide the HTTPS /mcp URL and Authorization header. Do not publish tokens. The evaluator endpoint is intentionally public and returns fresh isolated synthetic user tokens.

## 4. Evaluation and final submission

Run the complete disposable local suite with python verify_all.py --browser (Playwright/Chromium required). The test runner uses an isolated database and does not overwrite your reports. Run python evals.py --checkout --live --delay 12 --label final when the provider has sufficient quota; reports are written to evaluations/live/ (or evaluations/offline/ when --live is omitted). BASE_URL points at the host. Record measured values, mode count, first-turn and whole-task latency, token usage, constraint violations and cost. Preserve previous reports, including any rate-limited runs, under evaluations/.

Confirm the final public URLs and README instructions. Do not claim deployed verification until the public smoke test actually succeeds. In the walkthrough show the Inspector connection, safety rejection, valid preview, high-value two-step confirmation, cart edit invalidating a preview, one actual eval failure and change, group flow and live model trace.

Submit public repository URL and deployed app/MCP information as requested on the portal. Check the exact deadline and required fields in the actual submission form. Links lock after submission; review them first.
