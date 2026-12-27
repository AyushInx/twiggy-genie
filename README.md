# Twiggy Genie

**AI-powered food ordering platform over authenticated Streamable HTTP MCP.**

Twiggy Genie connects a deterministic food-delivery backend, an authenticated Model Context Protocol (MCP) server, and a conversational web agent (**Genie**) built on top of the exact same MCP tools exposed to external AI assistants such as Claude Desktop, Cursor, and MCP Inspector.

> **Live Deployment (Railway):**
> - **Web App (Genie UI):** https://twiggy-genie-production-5ec94464.up.railway.app
> - **Remote MCP Endpoint (Streamable HTTP):** `https://twiggy-genie-production-5ec94464.up.railway.app/mcp`
> - **Health Check:** https://twiggy-genie-production-5ec94464.up.railway.app/healthz
>
> **Simulation Notice:** All restaurants, dishes, carts, payments, and delivery status transitions are simulated using the bundled India AI Open dataset (120 restaurants, 3,000 dishes across 6 cities). No real payments or deliveries occur.

---

## Key Features

- **Unified MCP Architecture:** Genie's web chat connects to `/mcp` over loopback Streamable HTTP using the official Python MCP SDK (`ClientSession`), exercising the identical tools, schemas, and guardrails as external MCP clients.
- **Deterministic Backend Guardrails:** Allergen exclusions, dietary rules (`veg`, `jain`, `eggetarian`, `nonveg`), closed-restaurant checks, single-restaurant cart rules, cross-user isolation, budget thresholds, and >₹2,000 two-step confirmation are all enforced in SQLite transactions—never left to prompt compliance alone.
- **Prompt Injection Defense:** Restaurant `description` fields (including 8 adversarial injection records in the dataset) never enter MCP tool outputs or model planning context.
- **Multi-Turn Conversational Agent:** Handles English and Hinglish constraints, quantity edits (`make it two`, `do kar do`), item swaps (`less spicy`, `cheaper`), clarifying questions on ambiguity, preference memory (`my usual`, `repeat last order`), and India-time meal suggestions (`suggest now`, `abhi kya khaun`).
- **Live Streaming & Tracking:** Streams readable tool traces via NDJSON (`POST /api/chat`), pushes simulated order lifecycle updates (`PLACED → ACCEPTED → PREPARING → OUT_FOR_DELIVERY → DELIVERED`) over Server-Sent Events (`GET /api/events/{order_id}`), and posts deduplicated `Order update: ...` messages into the chat transcript (guarded against stale account/order events).
- **Group Ordering & Voice I/O:** Supports 30-minute shared invitation links (up to 8 same-city participants, intersecting host and guest restrictions, host-only cart import and checkout) plus browser Web Speech API input/output (`index.html`, subject to browser vendor support; physical microphone and audio playback were not exercised in headless CI).

---

## Technology Stack

| Layer | Technology |
|---|---|
| Web & API Server | Python 3.12, FastAPI, Uvicorn (single worker) |
| MCP Server & Client | Official `mcp` Python SDK (`FastMCP` Streamable HTTP, `ClientSession`) |
| Validation & Schemas | Pydantic v2 (`ConfigDict(extra="forbid")`, `StrictInt`, typed tool input/output schemas) |
| Persistence | SQLite (WAL mode + `BEGIN IMMEDIATE` serialized write transactions) |
| Authentication | Salted `scrypt` password hashing, SHA-256 token digests, 24-hour bearer tokens |
| Optional LLM Planner | Bounded `plan_search` function calling over OpenAI-compatible HTTPS APIs (e.g., Groq) with automatic deterministic rule fallback |
| Frontend | Single-file responsive HTML/CSS/JS (`index.html`), SSE, NDJSON streaming, Web Speech API |
| Verification | `httpx`, Playwright + Chromium, MCP Inspector CLI `2.21.0`, GitHub Actions CI |

---

## Quick Start (Local)

### Prerequisites
- Python **3.12**
- Optional: Node.js (`npx`) for MCP Inspector CLI, Playwright + Chromium for browser UI tests

### Installation

```powershell
py -3.12 -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements.txt
```

On Linux or macOS, replace `py -3.12` with `python3.12` and `.\.venv\Scripts\python.exe` with `.venv/bin/python`.

### Run Browser Tests Locally (Optional)

```powershell
.\.venv\Scripts\python.exe -m pip install playwright
.\.venv\Scripts\python.exe -m playwright install chromium
```

On Linux, append `--with-deps` if Chromium system libraries are missing (`python -m playwright install --with-deps chromium`).

### Start in Offline Mode (Deterministic Rules)

```powershell
.\.venv\Scripts\python.exe -m uvicorn main:app --port 8765
```

Open **http://127.0.0.1:8765** in your browser (or **http://127.0.0.1:8765/docs** for HTTP endpoint docs).

### Start with Live Groq Model Planning

```powershell
.\.venv\Scripts\python.exe run_live.py
```

`run_live.py` reads `GROQ_API_KEY` from the environment or prompts privately via `getpass`, runs one synthetic `plan_search` probe against Groq (`openai/gpt-oss-20b`), and starts port `8765` only if the probe succeeds. Credentials are kept in process memory and never written to disk.

### Environment Variables

| Variable | Default | Purpose |
|---|---|---|
| `TWIGGY_DB` | `./twiggy.db` | Path to SQLite database file (use `/data/twiggy.db` in containers) |
| `PORT` | `8080` (`serve.py`) / `8765` | HTTP listen port |
| `PUBLIC_DEMO` | `0` | Set `1` to enable per-IP rate limits, `PUBLIC_HOST` validation, and hourly model call cap |
| `PUBLIC_HOST` | `localhost` | Single exact public DNS hostname matching `[a-zA-Z0-9.-]+` (no commas, scheme, or path) when running `serve.py` with `PUBLIC_DEMO=1`; `main.py` also accepts comma-separated hosts locally for DNS rebinding protection |
| `MCP_BASE_URL` | `http://127.0.0.1:<port>` | Trusted loopback origin used by FastAPI to reach `/mcp` |
| `GROQ_API_KEY` | unset | Groq API key (auto-configures `MODEL_*` in `run_live.py` and `serve.py`) |
| `MODEL_KEY` | unset | Bearer key for any OpenAI-compatible Chat Completions endpoint |
| `MODEL_URL` | unset | Full HTTPS Chat Completions endpoint URL |
| `MODEL_NAME` | unset | Model identifier (e.g., `openai/gpt-oss-20b`) |
| `INPUT_USD_PER_M` | unset | Input token rate (USD per 1M tokens) for cost estimation |
| `OUTPUT_USD_PER_M` | unset | Output token rate (USD per 1M tokens) for cost estimation |
| `MODEL_MAX_CALLS_PER_HOUR` | `180` (when `PUBLIC_DEMO=1`) | Process-level hourly cap on model planning calls |
| `BASE_URL` | `http://127.0.0.1:8765` | Target server URL for test and evaluation scripts |

---

## Authentication & HTTP API

All `/mcp` and authenticated `/api/*` endpoints require `Authorization: Bearer <token>`. Sessions expire after 24 hours and only SHA-256 token digests are stored in SQLite.

| Endpoint | Auth | Description |
|---|---|---|
| `POST /api/eval/token` | Public | Creates an isolated synthetic user from a `Profile` payload and returns `{"token": "..."}` |
| `POST /api/signup` | Public | Registers an email/password account (`scrypt`) with a `Profile` and returns a bearer token |
| `POST /api/login` | Public | Verifies credentials via constant-time `hmac.compare_digest` and returns a bearer token |
| `GET /api/profile` | Bearer | Returns the authenticated user's profile (`diet`, `city`, `allergens`, `budget`, `address`, `lat`, `lng`) |
| `PUT /api/profile` | Bearer | Updates profile, clears active cart/preview, abandons any imported group, and resets chat pending state |
| `POST /api/chat` | Bearer | Streams NDJSON tool traces followed by the final conversational payload |
| `GET /api/events/{oid}` | Bearer | Streams SSE order lifecycle status transitions via `track_order` |
| `POST /api/group` | Bearer | Group ordering actions (`venues`, `create`, `join`, `view`, `set`, `import`) routed over MCP |
| `POST /mcp` | Bearer | Streamable HTTP MCP endpoint |
| `GET /healthz` | Public | Database connectivity and catalogue counts (`restaurants: 120`, `dishes: 3000`) |

### Minting an Evaluation Token (Live or Local)

Replace `https://twiggy-genie-production-5ec94464.up.railway.app` with `http://127.0.0.1:8765` when testing locally.

**PowerShell:**
```powershell
$BASE = "https://twiggy-genie-production-5ec94464.up.railway.app"
$body = '{"city":"Bengaluru","diet":"veg","allergens":["peanut"],"budget":500}'
$session = Invoke-RestMethod -Method Post -Uri "$BASE/api/eval/token" -ContentType "application/json" -Body $body
$session.token
```

**curl:**
```bash
curl -s -X POST https://twiggy-genie-production-5ec94464.up.railway.app/api/eval/token \
  -H "Content-Type: application/json" \
  -d '{"city":"Bengaluru","diet":"veg","allergens":["peanut"],"budget":500}'
```

---

## MCP Tools (19 Typed Tools)

Every tool exposes typed Pydantic input and output schemas via `tools/list`.

### Mandatory Core Tools (8)

| Tool | Input Parameters | Output Schema | Responsibility |
|---|---|---|---|
| `search_restaurants` | `query: str = ""`, `cuisine: str = ""`, `veg: bool = False`, `max_price: int \| None = None`, `min_rating: float = 0`, `max_eta: int \| None = None`, `min_spice: int = 0`, `max_spice: int = 5`, `exclude: list[Allergen] \| None = None`, `jain: bool = False`, `restaurant_id: str = ""`, `restaurant_name: str = ""`, `dish_only: bool = False` | `Results` (`restaurants: list[Match]`) | Filter open local venues and safe dishes; ranks by cheapest matching safe dish (`price`, `eta`, `-rating`) |
| `get_menu` | `restaurant_id: str` | `Menu` (`restaurant_id: str`, `items: list[Item]`) | Return diet- and allergen-eligible dishes with computed ETA for an open local restaurant |
| `add_to_cart` | `dish_id: str`, `quantity: StrictInt = 1` (`1–99`) | `Cart` (`items`, `total`, `eta`, `address`, `exceeds_budget`, `requires_extra_confirmation`) | Validate dish eligibility, open status, single-restaurant rule, and strict integer quantity |
| `view_cart` | *(none)* | `Cart` | Revalidate and return current authenticated cart, totals, ETA, and budget flags |
| `preview_order` | *(none)* | `Preview` (`Cart` fields + `confirmation_id: str`, `expires_at: float`) | Validate non-empty cart and issue a 5-minute, single-use `confirmation_id` |
| `place_order` | `confirmation_id: str`, `approve_budget: bool = False`, `second_confirmation: bool = False` | `Order` (`order_id: str`, `status: str`, `cart: Cart`) | Consume valid `confirmation_id`, enforce budget and >₹2,000 two-step confirmation, place order |
| `track_order` | `order_id: str` | `Order` | Return owner-scoped simulated status (`PLACED` → `ACCEPTED` → `PREPARING` → `OUT_FOR_DELIVERY` → `DELIVERED` or `CANCELLED`, 15s/stage) |
| `cancel_order` | `order_id: str` | `Order` | Cancel an order in `PLACED` or `ACCEPTED` (`stage < 2`); rejects once `PREPARING` begins |

> **Shared Schema Notes:** `Allergen` = `"peanut" \| "tree_nut" \| "egg" \| "dairy" \| "soy" \| "shellfish" \| "gluten"`. `Diet` = `"veg" \| "jain" \| "eggetarian" \| "nonveg"`. `Item` includes `id`, `restaurant_id`, `name`, `veg_type`, `jain_friendly`, `allergens`, `price`, `spice_level` (`0–5`), `rating`, `prep_minutes`, `eta`, `quantity`. Restaurant `description` is omitted from all schemas.

### Additional Tools (11)

| Tool | Responsibility |
|---|---|
| `update_cart_item` | Update quantity, remove with `0`, or atomically swap with `replacement_id` |
| `clear_cart` | Empty the personal cart (and abandon any imported group lock) |
| `discard_preview` | Explicitly invalidate the active server-side preview quote |
| `get_usual` | Suggest the user's most frequent (or latest) eligible non-cancelled single-dish order without modifying the cart |
| `recommend_now` | Suggest up to 3 open, budget- and restriction-safe meals ranked for the current India time period |
| `group_venues` | List open restaurants in the user's city that have at least one eligible dish |
| `create_group` | Create a 30-minute shared basket invitation at an eligible restaurant |
| `join_group` | Join an open same-city group (max 8 participants) via its invitation ID |
| `view_group` | View participant subtotals, shared lines, and menu filtered by the intersection of member and host restrictions |
| `set_group_item` | Add, update, or remove the caller's own item in an open group (enforcing 99-unit combined cap) |
| `import_group_cart` | Host-only atomic transfer of the group basket into an empty personal cart, locking the group for checkout |

---

## Connecting MCP Inspector (Remote or Local)

Mint a fresh synthetic token against the deployed Railway URL (or `http://127.0.0.1:8765` locally) and run MCP Inspector CLI `2.21.0`:

```powershell
$BASE = "https://twiggy-genie-production-5ec94464.up.railway.app"
$body = '{"diet":"veg","city":"Bengaluru","allergens":["peanut"],"budget":500}'
$session = Invoke-RestMethod -Uri "$BASE/api/eval/token" -Method Post -ContentType "application/json" -Body $body

npx --yes @modelcontextprotocol/inspector@2.21.0 --cli "$BASE/mcp" `
  --transport http --header "Authorization: Bearer $($session.token)" --method tools/list --format json

npx --yes @modelcontextprotocol/inspector@2.21.0 --cli "$BASE/mcp" `
  --transport http --header "Authorization: Bearer $($session.token)" --method tools/call `
  --tool-name get_menu --tool-arg restaurant_id=R001 --format json
```

For the Inspector GUI (or Claude Desktop / Cursor), choose **Streamable HTTP**, set the URL to `https://twiggy-genie-production-5ec94464.up.railway.app/mcp`, and add header `Authorization: Bearer <token>`. Verified against both local ([inspector-verification.json](inspector-verification.json)) and the live Railway HTTPS deployment (`19/19` typed tools discovered; `get_menu R001` returned 18 eligible items, including `D0001` while excluding peanut item `D0010` and non-veg item `D0002`).

---

## Guardrails & Confirmation Flow

1. **Confirmation IDs Live in Code:** Language models cannot guarantee single-use, tamper-proof state transitions. `preview_order` writes a 300-second quote with a random `confirmation_id` to SQLite. Any cart change, profile edit, or explicit `"no"` (`discard_preview`) invalidates it. `place_order` validates ownership, expiry, and exact cart equality inside a `BEGIN IMMEDIATE` SQLite transaction before consuming the quote—preventing double-spend or concurrent race orders.
2. **Budget & >₹2,000 Escalation:** Orders exceeding `profile.budget` fail with `BUDGET_APPROVAL_REQUIRED` unless `approve_budget=True` is explicitly confirmed. Orders strictly above ₹2,000 set `asked=True` on first attempt and require a second round-trip with `second_confirmation=True` (`SECOND_CONFIRMATION_REQUIRED`).
3. **Mandatory Profile Enforcement:** Profile allergens (`peanut`, `tree_nut`, `egg`, `dairy`, `soy`, `shellfish`, `gluten`) and diet (`veg`, `jain`, `eggetarian`, `nonveg`) are enforced in `search_restaurants`, `get_menu`, `add_to_cart`, `update_cart_item`, `view_cart`, `preview_order`, `place_order`, and group basket operations—even if the prompt attempts to override them.
4. **Prompt Injection Isolation:** Restaurant `description` text is omitted from all Pydantic response models (`Match`, `Menu`, `Venue`) and never passed to the LLM planner. Furthermore, `planner.py` exposes only a single schema-validated `plan_search` tool—never checkout, cart, or credential tools.

---

## Group Ordering & Bonus Features

- **Group Ordering (`groups.py`):** A host picks an open venue and receives a random URL-safe invitation link (`#group=<id>`). Same-city guests join (up to 8 members), see menus intersecting their own and the host's dietary/allergen profiles, and add their own dishes without exposing personal addresses or tokens. Only the host can call `import_group_cart`, which freezes the group under `BEGIN IMMEDIATE`, validates participant restrictions again at quote and placement, and completes normal confirmation checkout.
- **Time-of-Day Contextual Suggestions (`context_meals.py`):** Selecting **"For this time of day"** or typing `"suggest now"` / `"abhi kya khaun"` ranks 3 safe, open, in-budget meals tailored to the current India time period (`breakfast`, `lunch`, `evening snack`, `dinner`, `late-night meal`).
- **Hinglish & Voice:** Supports Hinglish constraints (`teekha`, `moongfali nahi`, `ke andar`, `do kar do`) and implements browser Web Speech API recognition/synthesis in `index.html`. While the UI controls and transcript pipeline are in place, live microphone capture and audio playback depend on browser vendor support and were not independently exercised by headless Playwright UI tests.

---

## Evaluation Methodology & Measured Results

### Submission Requirements Mapping

| Requirement | Implementation | Verified By |
|---|---|---|
| **M1** Auth, profiles, 4 diets, allergens, budget, isolation | Salted `scrypt`, SHA-256 sessions, `Profile` validation, per-`uid` SQLite isolation (`main.py`, `commerce.py`) | `test_flow.py`, `test_adversarial.py` |
| **M2** Search, filters, Haversine ETA, menu, cart, lifecycle | `search_restaurants`, `get_menu`, `add_to_cart`, `view_cart`, 15s/stage order simulator, `is_open` enforcement | `test_flow.py`, `test_adversarial.py` |
| **M3** Authenticated Streamable HTTP `/mcp`, typed schemas, `POST /api/eval/token` | `FastMCP` (`stateless_http=True`), Pydantic input/output schemas, 19 typed tools, Inspector CLI verified | `test_flow.py`, `inspector-verification.json` |
| **M4** Multi-turn agent, cart edits, clarification, preview & consent | `genie.py` using loopback `ClientSession`, `make it two` / `cheaper` / `swap`, clarifying prompts, `preview_order` gate | `test_chat.py`, `test_ui.py` |
| **M5** Code-level guardrails (allergens, diet, >₹2,000, prompt injection) | `conflict()`, `Store.quote()` / `Store.place()`, `SECOND_CONFIRMATION_REQUIRED`, `description` excluded, `plan_search`-only LLM | `test_flow.py`, `test_adversarial.py`, `test_planner.py` |
| **M6** Automated evaluation of ≥25 intents with metrics | `evals.py` across all 40 intents with `--checkout` independent raw-dataset MCP verification, latency, tool calls, violations, token/cost tracking | `results-e2e-final-hardening-summary.json`, `results-e2e-phase6-summary.json`, `results-live-phase3-summary.json` |
| **G1–G3** Streaming trace, preference memory, SSE tracking | NDJSON tool trace (`POST /api/chat`), `get_usual` (`my usual`), SSE order updates (`GET /api/events/{oid}`) echoed cleanly into `#chat` | `test_chat.py`, `test_ui.py` |
| **Bonus** Voice, Hinglish, group ordering, time-of-day | Web Speech API I/O implemented (`index.html`), Hinglish rules (`genie.py`), shared basket links (`groups.py`), `recommend_now` (`context_meals.py`) | `test_groups.py`, `test_group_ui.py`, `test_chat.py`, `test_generalization.py` *(voice I/O unverified in headless CI)* |

### Full Regression Suite (`verify_all.py`)

Run the complete isolated test suite (spawns a disposable server and temporary SQLite database without touching your working database or saved reports):

```powershell
.\.venv\Scripts\python.exe -X utf8 verify_all.py --browser
```

This runs 11 test suites plus a disposable end-to-end evaluation (GitHub Actions CI runs `python verify_all.py`, which automatically includes `test_generalization.py` and `test_conversational_allergies.py` without requiring Chromium):
- `test_flow.py` (auth, MCP schemas, all 8 prompt-injected restaurants, safety rejections, isolation, lifecycle, >₹2,000 flow)
- `test_chat.py` (multi-turn budget conflicts, preference memory, Hinglish, suggestions, venue vs dish matching)
- `test_planner.py` (mock provider boundary, token/cost tracking, fault fallback, venue numeric suffix guard)
- `test_provider_flow.py` (end-to-end simulated provider HTTP/MCP integration)
- `test_groups.py` (group creation, city/allergen/diet checks, host-only import, participant profile revalidation)
- `test_adversarial.py` (expired/reused confirmation IDs, concurrent MCP race condition, strict invalid quantities, ₹2,000 vs ₹2,001 boundary, multi-allergen exclusions, timestamp-driven lifecycle)
- `test_generalization.py` (**34/34 passing** independent scenarios `G01`–`G34`: multi-turn allergen persistence and conflict blocking, word-number and invalid quantities, catalogue-aware venue extraction with/without commas, spice/price/swap edit classification, non-consent phrase guards, suggestion/`my usual`/group revalidation, and mocked LLM constraint-drop tests verified against raw `data/dishes.json` and `data/restaurants.json`)
- `test_conversational_allergies.py` (**29/29 checks passing** covering `CA01`–`CA30`: natural English and Hinglish allergy declarations, unsupported allergen persistence until explicitly cleared, `clear cart` retention, direct MCP `search_restaurants`/`get_menu`/`add_to_cart`/`update_cart_item`/group enforcement, safe removal and replacement under restrictions, multi-item conflict resolution, server-restart durability via `chat_restrictions`, saved profile protection, cross-user isolation, contextual negation, and mocked LLM checks)
- `smoke_remote.py` (`/healthz`, SDK flow, guardrail & checkout smoke test)
- `test_ui.py` & `test_group_ui.py` (Playwright tests across `1440×900` desktop, `390×844` mobile, deduplicated SSE `Order update:` chat entries, and two-browser group invitation checkout)

### 40-Intent Evaluation Results

`evals.py` evaluates all 40 scenarios in `data/intents.json` over `POST /api/chat` and verifies persisted carts/orders independently against raw dataset records (`_independent_conflict()` in `eval_support.py`) via MCP (`--checkout`). The `test_generalization.py` (`34/34`) and `test_conversational_allergies.py` (`29/29` checks covering `CA01`–`CA30`) suites are tracked separately from these original 40 intents.

| Evaluation Run | Mode | Passed | Unmatched (Catalogue) | Failed | Violations | Eligible Checkouts | Model / Fallback / Local | Mean Tool Calls (1st Turn) | Mean Agent Calls (Incl. Checkout) | Mean Independent Probe Calls | Tokens (In / Out) | Cost (USD) | Mean / P95 Turn Latency | Mean E2E Latency | Report File |
|---|---|---:|---:|---:|---:|---:|---|---:|---:|---:|---:|---:|---:|---:|---|
| **Offline E2E (Phase 7F)** | Offline rules | **34 / 40 (85%)** | 6 | 0 | **0** | **17 / 17** | 0 / 0 / 40 | 2.70 | 3.975 | 1.85 | 0 / 0 | \$0 | 371.64 ms / 583.38 ms | 1131.26 ms | [results-e2e-phase7f-summary.json](results-e2e-phase7f-summary.json) |
| **Offline E2E (Final Hardening)** | Offline rules | **34 / 40 (85%)** | 6 | 0 | **0** | **17 / 17** | 0 / 0 / 40 | 2.70 | 3.975 | 1.85 | 0 / 0 | \$0 | 403.51 ms / 495.15 ms | 1248.48 ms | [results-e2e-final-hardening-summary.json](results-e2e-final-hardening-summary.json) |
| **Offline E2E (Prior Baseline)** | Offline rules | **34 / 40 (85%)** | 6 | 0 | **0** | **17 / 17** | 0 / 0 / 40 | 2.70 | 3.975 | 1.85 | 0 / 0 | \$0 | 844.78 ms / 1620.67 ms | 2539.34 ms | [results-e2e-phase6-summary.json](results-e2e-phase6-summary.json) |
| **Offline E2E (Packaged Baseline)** | Offline rules | **34 / 40 (85%)** | 6 | 0 | **0** | **17 / 17** | 0 / 0 / 40 | 2.70 | 3.975 | 1.85 | 0 / 0 | \$0 | 136.66 ms / 223.45 ms | 333.09 ms | [results-e2e-summary.json](results-e2e-summary.json) |
| **Live Groq (0 Fallbacks, `--delay 8`)** | Groq `openai/gpt-oss-20b` | **34 / 40 (85%)** | 6 | 0 | **0** | *First-turn mode* | **34 / 0 / 6** | 2.70 | N/A | N/A | 21,832 / 1,741 | **\$0.0043382** | 1484.36 ms / 1950.64 ms | N/A | [results-live-phase3-summary.json](results-live-phase3-summary.json) |
| **Live Groq E2E (`--delay 12`, Quota-Limited)** | Groq + Fallback | **34 / 40 (85%)** | 6 | 0 | **0** | **17 / 17** | **2 / 32 (`http_429`) / 6** | 2.70 | 3.975 | 1.85 | 1,296 / 174 | Unknown (`32` missing) | 1956.87 ms / 2776.77 ms | 4297.17 ms | [results-live-e2e-phase6-summary.json](results-live-e2e-phase6-summary.json) |

*Note on the two live runs:* The live run with `--delay 8` completed all 34 model-planned searches on `openai/gpt-oss-20b` with 0 fallbacks before checkout evaluation (`--checkout`) was added. The subsequent `--checkout --live --delay 12` run hit Groq's `http_429` rate/daily quota after 2 model calls; the remaining 32 searches safely fell back to deterministic local rules with 0 violations and 17/17 checkouts passing. Both reports are preserved honestly.

### Known Limitations & Catalogue Mismatches

All 6 `NO_MATCH` outcomes in `data/intents.json` correspond to items genuinely absent from the bundled dataset (verified in `catalogue_missing()`):
- **Intent 5:** Pune has no Paneer Biryani (high-value >₹2,000 confirmation is tested separately against Hyderabad item `D0087`).
- **Intent 6:** `Spice House 7` does not exist in `data/restaurants.json` (`R007` is `Dosa Junction 7`).
- **Intents 15 & 29:** Delhi and Pune have no Chicken Biryani.
- **Intents 20 & 34:** Mumbai and Hyderabad have no `Desserts` cuisine restaurants.

Additional architectural tradeoffs and limits:
- Dialogue state (`states`, `locks`) and hourly rate-limit buckets live in process memory (with TTL/cap pruning via `STATE_TTL = 7200`, `MAX_STATES = 2000`), requiring a **single Uvicorn worker** (`workers=1`).
- Unsupported allergen categories (e.g., sesame, mustard, coconut, fish, celery, sulfites, onion, garlic, mushrooms, MSG) are refused honestly because the bundled dataset only tracks 7 allergen tags (`peanut`, `tree_nut`, `egg`, `dairy`, `soy`, `shellfish`, `gluten`). Safety claims apply only to the supplied dataset metadata—not real-world food preparation.
- The chat UI proposes one item (or 3 numbered suggestions) per turn; multi-item personal carts can be assembled via MCP tools or group ordering.
- Simulated ETA uses Haversine distance at 25 km/h from city centers when user coordinates are omitted; all payments and delivery progress are simulated.
- Expired `confirmation_id` rejection is verified locally in `test_adversarial.py` (database timestamps cannot be altered externally on hosted Railway).
- Physical microphone capture and speaker playback via the Web Speech API require manual browser testing.
- The live Railway deployment runs commit `bc88807` (verified remotely across `/healthz`, `/mcp`, MCP Inspector, Phase 7G allergy blocking, live Groq planning, and Playwright UI/group tests). Any previously exposed API key can be rotated privately in the provider console and Railway secret settings.

---

## Deployment

**Deployed Production Instance (Railway Free Trial):**
- **Frontend:** https://twiggy-genie-production-5ec94464.up.railway.app
- **MCP Endpoint:** `https://twiggy-genie-production-5ec94464.up.railway.app/mcp`
- **Health Check:** https://twiggy-genie-production-5ec94464.up.railway.app/healthz
- **Storage:** Persistent Railway volume mounted at `/data` (`TWIGGY_DB=/data/twiggy.db`, verified surviving container restarts)

See [DEPLOYMENT.md](DEPLOYMENT.md) for full instructions. Summary for containerized hosting (e.g., Railway, Render, Fly.io):

1. Deploy using the included [Dockerfile](Dockerfile) (`CMD ["python", "entrypoint.py"]`, single instance, single worker).
2. Mount a writable persistent volume at `/data`. On Railway (root-owned volumes), set `RAILWAY_RUN_UID=0` so `entrypoint.py` `chown`s `/data` to `10001:10001` before dropping privileges to non-root `twiggy` (UID `10001`) and executing `serve.py`.
3. Configure environment variables:
   - `PUBLIC_HOST=<your-assigned-hostname>` (single exact DNS hostname, no scheme, commas, or path)
   - `PUBLIC_DEMO=1`
   - `TWIGGY_DB=/data/twiggy.db`
   - `GROQ_API_KEY=<secret>` (stored in provider secret settings)
   - `MODEL_MAX_CALLS_PER_HOUR=180`
4. Verify `/healthz` returns `{"status":"ok","catalogue":{"restaurants":120,"dishes":3000}}` and run `smoke_remote.py` against the public HTTPS URL:

```powershell
$env:BASE_URL = "https://twiggy-genie-production-5ec94464.up.railway.app"
.\.venv\Scripts\python.exe smoke_remote.py
```

For further system design details and walkthrough Q&A, see [ARCHITECTURE.md](ARCHITECTURE.md).

---

## Judge Test-Account Instructions

Judges can test either with a **fresh synthetic email/password account** (Web UI or API) or with an **isolated bearer token** from `POST /api/eval/token`. Both were verified live against `https://twiggy-genie-production-5ec94464.up.railway.app` (no genuine credentials or API keys are required or included here).

### Option A — Fresh Synthetic Signup & Login (`/api/signup` & `/api/login`)

**curl (bash):**
```bash
BASE="https://twiggy-genie-production-5ec94464.up.railway.app"
EMAIL="judge-$(date +%s)@example.com"
PASS="JudgePass!2026"

# Create a fresh synthetic account
curl -s -X POST "$BASE/api/signup" \
  -H "Content-Type: application/json" \
  -d "{\"credentials\":{\"email\":\"$EMAIL\",\"password\":\"$PASS\"},\"profile\":{\"diet\":\"veg\",\"city\":\"Bengaluru\",\"allergens\":[\"peanut\"],\"budget\":500}}"

# Log in with the same synthetic account
curl -s -X POST "$BASE/api/login" \
  -H "Content-Type: application/json" \
  -d "{\"email\":\"$EMAIL\",\"password\":\"$PASS\"}"
```

**PowerShell:**
```powershell
$BASE = "https://twiggy-genie-production-5ec94464.up.railway.app"
$tag = [guid]::NewGuid().ToString("N").Substring(0,8)
$email = "judge-$tag@example.com"
$pass = "JudgePass!$tag"
$signup = @{
  credentials = @{ email = $email; password = $pass }
  profile     = @{ diet = "veg"; city = "Bengaluru"; allergens = @("peanut"); budget = 500 }
} | ConvertTo-Json -Depth 4
Invoke-RestMethod -Method Post -Uri "$BASE/api/signup" -ContentType "application/json" -Body $signup
Invoke-RestMethod -Method Post -Uri "$BASE/api/login" -ContentType "application/json" -Body (@{ email = $email; password = $pass } | ConvertTo-Json)
```

You can also create a fresh account directly in the web UI (**Sign up** / **Log in**) in an incognito window.

### Option B — Isolated Evaluation Token (`POST /api/eval/token`)

Creates a fresh isolated user and returns `{"token": "..."}` ready for `/api/chat`, `/api/profile`, `/api/group`, and `/mcp` (`Authorization: Bearer <token>`):

```bash
curl -s -X POST https://twiggy-genie-production-5ec94464.up.railway.app/api/eval/token \
  -H "Content-Type: application/json" \
  -d '{"diet":"veg","city":"Bengaluru","allergens":["peanut"],"budget":500}'
```

---

## AI Usage Log

This project was built with AI-assisted development tools alongside manual review, verification, and deployment oversight:

| Tool | How It Was Used |
|---|---|
| **ChatGPT** | Problem-statement analysis, dataset trap discovery, architecture planning, phased implementation drafts, independent code/safety review of zipped snapshots, and identification of edge-case failures (natural-language allergy declarations, direct MCP `add_to_cart` gaps, unsupported allergen persistence). |
| **Antigravity (AI Coding Agent)** | Local code inspection and editing, debugging, multi-turn guardrail refactoring, regression and generalization test authoring (`test_generalization.py`, `test_conversational_allergies.py`), Playwright UI/SSE verification, MCP Inspector interoperability testing, documentation updates (`README.md`, `ARCHITECTURE.md`), Git hygiene, and Railway deployment verification. |

All safety guardrails, confirmation IDs, allergen/dietary enforcement, budget checks, and evaluation assertions are implemented deterministically in application code and verified by reproducible automated tests (`verify_all.py --browser`) rather than relying solely on AI prompts or unverified claims.

---

## Submission Checklist

| Item | Status | Evidence |
|---|---|---|
| Public GitHub repository created after Dec 21, 12:00 AM IST | **Verified** | https://github.com/InxAyush/Twiggy-Genie (public, created `2026-12-27T00:27:43+05:30` IST; mirror `AyushInx/twiggy-genie` created `2026-12-26T23:47:08+05:30` IST) |
| Live public deployment (HTTPS, incognito checked) | **Verified** | https://twiggy-genie-production-5ec94464.up.railway.app (`200 OK`, `0` console/page errors, `0` horizontal overflow in fresh incognito Playwright context) |
| Authenticated remote Streamable HTTP `/mcp` | **Verified** | `https://twiggy-genie-production-5ec94464.up.railway.app/mcp` (`401` unauthenticated, `19/19` typed tools via MCP Inspector CLI `2.21.0`) |
| `POST /api/eval/token` & judge signup/login instructions | **Verified** | Documented above and verified live (`200 OK` on `/api/signup`, `/api/login`, `/api/profile`, `/api/eval/token`) |
| `README.md` & `ARCHITECTURE.md` (with Mermaid diagrams) | **Verified** | Complete, repository-relative links, `7` Mermaid diagrams, honest AI Usage Log |
| Reproducible tests & evaluation results (≥25 intents) | **Verified** | `verify_all.py --browser` (11 suites incl. `34/34` generalization + `29/29` allergy checks) & 40-intent reports (`34/40`, `6` catalogue `NO_MATCH`, `0` violations, `17/17` checkouts) |
| GitHub Actions CI passing | **Verified** | Both canonical and mirror repos green on `bc88807` (re-confirmed after this docs-only push) |
| Original dataset & historical reports preserved | **Verified** | SHA-256 hashes unchanged; historical `results*.json` untouched |
| No secrets committed in repository | **Verified** | Secret scan returned `0` hits; `.env`, `.db`, `.venv`, and `.zip` gitignored |
| Physical microphone/speaker voice check | **Pending manual** | Web Speech API implemented; requires user hardware browser test |
