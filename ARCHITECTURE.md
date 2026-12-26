# Architecture & Design Walkthrough

This document details the architecture, security boundaries, data model, and key engineering decisions behind **Twiggy Genie**.

---

## 1. Overall System Architecture

Genie's web chat (`index.html` → `genie.py`) does **not** bypass the MCP boundary—it initializes an official `mcp.ClientSession` over loopback Streamable HTTP (`client.py` → `/mcp`) using the user's bearer token, sharing the exact same typed tools and code-enforced guardrails as external MCP clients.

```mermaid
flowchart TD
    UI["Web UI (index.html)"] -->|"POST /api/chat (NDJSON)"| API["FastAPI App (main.py)"]
    UI -->|"GET /api/events/{oid} (SSE)"| API
    UI -->|"POST /api/group"| API
    API -->|"Security Limits"| SEC["DemoLimits (security.py)"]
    API -->|"Conversation Turn"| AGENT["Genie Agent (genie.py)"]
    AGENT -->|"Filter Extraction Only"| PLAN["Bounded LLM Planner (planner.py)"]
    PLAN -.->|"Optional HTTPS plan_search"| LLM["External LLM (e.g., Groq)"]
    AGENT -->|"Official MCP ClientSession"| CLIENT["Loopback Client (client.py)"]
    EXT["External MCP Client (Claude / Cursor / Inspector)"] -->|"Streamable HTTP + Bearer"| MCP["FastMCP Server (/mcp)"]
    CLIENT -->|"Streamable HTTP + Bearer"| MCP
    MCP -->|"Auth & Ownership Context"| COMM["Commerce & Guardrails (commerce.py)"]
    MCP -->|"Shared Basket Logic"| GRP["Group Ordering (groups.py)"]
    MCP -->|"Meal-Period Ranking"| CTX["Time Suggestions (context_meals.py)"]
    COMM --> DB[("SQLite WAL (twiggy.db)")]
    GRP --> DB
    COMM --> CAT["In-Memory Catalogue (restaurants.json, dishes.json)"]
```

---

## 2. MCP Request Lifecycle

Every request to `/mcp` or `/api/*` passes through `DemoLimits` (64 KiB body cap, optional per-IP rate limits) and the FastAPI auth middleware (which hashes the bearer token with SHA-256 and resolves `uid` via a thread-pooled, non-write-locked SQLite WAL query using `read_db()`).

```mermaid
sequenceDiagram
    participant U as User / External Client
    participant F as FastAPI Auth & Security
    participant G as genie.py + client.py
    participant M as FastMCP (/mcp)
    participant C as commerce.py (SQLite)

    U->>F: POST /api/chat (Bearer token, text)
    F->>C: read_db() SHA-256(token) lookup
    C-->>F: Authenticated uid
    F->>G: reply(uid, local_url, token, text)
    G->>M: Streamable HTTP initialize (Bearer token)
    G->>M: call_tool("view_cart")
    M->>C: BEGIN IMMEDIATE -> Store.summary()
    C-->>M: Validated Cart
    G->>G: Optional planner.propose() + deterministic regex parse
    G->>M: call_tool("search_restaurants", filters)
    M->>C: Filter open local venues, diet, allergens, ETA
    C-->>M: Safe Match list (no descriptions)
    G->>M: call_tool("add_to_cart", dish_id, quantity)
    G->>M: call_tool("preview_order")
    M->>C: Write 300s single-use quote to users.preview
    C-->>U: NDJSON tool events + preview summary
```

---

## 3. Order Confirmation & Guardrail Flow

### Why Confirmation IDs Live in Code

Language models are probabilistic: a model cannot reliably enforce single-use execution, prevent concurrent double-clicks, or guarantee that a cart wasn't modified between preview and checkout. Therefore, `preview_order` creates a server-side quote in SQLite (`confirmation_id`, 300-second `expires_at`, full `Cart` snapshot), and `place_order` validates and consumes it atomically inside `BEGIN IMMEDIATE`.

```mermaid
flowchart TD
    A["Cart Ready (Non-Empty)"] --> B["preview_order()"]
    B --> C["Validate Diet, Allergens, Open Venue & Group Snapshot"]
    C --> D["Persist 300s confirmation_id in SQLite"]
    D --> E["Present Total, ETA & Warnings to User"]
    E --> F{"Cart Modified / Profile Edited / Declined?"}
    F -->|Yes| X["Invalidate Quote (preview = NULL)"]
    F -->|No| G{"Explicit User Consent?"}
    G -->|No| E
    G -->|Yes| H{"exceeds_budget?"}
    H -->|Yes| I{"approve_budget == True?"}
    I -->|No| E1["Return BUDGET_APPROVAL_REQUIRED"]
    I -->|Yes| J{"Total > ₹2,000?"}
    H -->|No| J
    J -->|Yes| K{"preview.asked == True?"}
    K -->|No| L["Set preview.asked = True -> SECOND_CONFIRMATION_REQUIRED"]
    L --> E
    K -->|Yes| M{"second_confirmation == True?"}
    M -->|No| L
    M -->|Yes| N["Atomic Transaction: Consume Quote, Insert Order, Clear Cart"]
    J -->|No| N
```

---

## 4. Database Relationships

SQLite runs in `WAL` mode: `read_db()` opens a standard connection without `BEGIN IMMEDIATE` (used solely for non-mutating reads such as `/healthz` and token lookup rather than SQLite `mode=ro` or `PRAGMA query_only`), while `transaction()` uses `BEGIN IMMEDIATE` for serialized writes. SQLite tables do not declare `FOREIGN KEY` constraints (`PRAGMA foreign_keys` is not enabled); referential integrity and per-user ownership are enforced in application logic (`Store`, `groups.py`, `main.py`). The ER diagram below models these logical relationships. Catalogue IDs (`R001–R120`, `D0001–D3000`) are loaded read-only in memory from `data/*.json`.

```mermaid
erDiagram
    USERS ||--o{ SESSIONS : "authenticates"
    USERS ||--o{ ORDERS : "places"
    USERS ||--o{ GROUPS : "hosts"
    USERS ||--o{ GROUP_MEMBERS : "joins"
    GROUPS ||--|{ GROUP_MEMBERS : "contains (max 8)"
    GROUPS ||--o{ GROUP_ITEMS : "collects"
    USERS ||--o{ GROUP_ITEMS : "contributes"
    GROUPS ||--o| GROUP_IMPORTS : "locks into host cart"
    USERS ||--o| GROUP_IMPORTS : "imports"

    USERS {
        int id PK
        text email UK
        text password "salted scrypt"
        text profile "JSON Profile"
        text cart "JSON dish_id->qty"
        text preview "JSON Preview quote"
    }
    SESSIONS {
        text token PK "SHA-256 digest"
        int uid FK
        real expires
    }
    ORDERS {
        text id PK
        int uid FK
        real created
        text summary "JSON Cart snapshot"
        int cancelled
    }
    GROUPS {
        text id PK "URL-safe token"
        int host FK
        text rid "restaurant_id"
        real expires
        text status "OPEN|IMPORTED|PLACED|ABANDONED|EXPIRED"
    }
    GROUP_MEMBERS {
        text gid PK
        int uid PK
        int number UK "1=Host, 2..8=Guest"
    }
    GROUP_ITEMS {
        text gid PK
        int uid PK
        text dish_id PK
        int quantity
    }
    GROUP_IMPORTS {
        int host PK
        text gid UK
        text snapshot "JSON expected cart"
    }
```

---

## 5. Order Lifecycle & Simulator

Order progression is computed deterministically from the persisted SQLite `created` timestamp (advancing one stage every 15 seconds) so server restarts never lose order state. Cancellation is permitted only in `PLACED` or `ACCEPTED` (`stage < 2`).

```mermaid
stateDiagram-v2
    [*] --> PLACED : "place_order() consumes confirmation_id"
    PLACED --> ACCEPTED : "15s elapsed"
    ACCEPTED --> PREPARING : "30s elapsed"
    PREPARING --> OUT_FOR_DELIVERY : "45s elapsed"
    OUT_FOR_DELIVERY --> DELIVERED : "60s elapsed"
    PLACED --> CANCELLED : "cancel_order() allowed"
    ACCEPTED --> CANCELLED : "cancel_order() allowed"
    DELIVERED --> [*]
    CANCELLED --> [*]
```

---

## 6. Group Ordering Flow

Shared baskets enforce intersecting restrictions (both the participant's and the host's diet/allergens), keep addresses and tokens private, and restrict cart import and checkout strictly to the host.

```mermaid
sequenceDiagram
    participant H as Host Browser
    participant G as Guest Browser
    participant API as FastAPI / groups.py
    participant DB as SQLite (BEGIN IMMEDIATE)

    H->>API: create_group(R001)
    API->>DB: Insert groups (OPEN, +1800s) & member #1
    API-->>H: GroupView + #group=invite_token link
    G->>API: join_group(invite_token)
    API->>DB: Verify OPEN, same city, count < 8 -> insert member #2
    API-->>G: Menu filtered by (guest ∩ host) restrictions
    G->>API: set_group_item(D0001, qty)
    API->>DB: Validate dish, venue, restrictions, sum(qty) <= 99
    H->>API: import_group_cart(invite_token)
    API->>DB: Require host & empty personal cart -> lock IMPORTED + snapshot
    H->>API: preview_order() -> place_order()
    API->>DB: Recheck all participants' current profiles & snapshot
    DB-->>H: Order PLACED
    G->>API: view_group(invite_token)
    API-->>G: Group status PLACED (host address stays private)
```

---

## 7. AI Agent Decision Flow (Ask vs. Act)

`genie.py` uses deterministic state checks first, invokes the bounded `plan_search` LLM proposal (when enabled) only for new search queries, and applies deterministic local constraints on top so explicit prices, durations, allergens, and venue names cannot be overridden by model mistakes.

```mermaid
flowchart TD
    IN["User Message"] --> AUTH["Load Cart via view_cart()"]
    AUTH --> CONSENT{"Consent / Control Command? (yes, approve budget, clear, track, no)"}
    CONSENT -->|Yes| HANDLE["Validate State (require preview key / extra confirm) -> Execute MCP Action"]
    CONSENT -->|No| USUAL{"Usual / Repeat Order?"}
    USUAL -->|Yes| GETU["Call get_usual() -> add_to_cart() -> preview_order()"]
    USUAL -->|No| NOW{"Time Suggestion? (suggest now / abhi kya khaun)"}
    NOW -->|Yes| REC["Call recommend_now() -> Show 3 Choices (no cart change)"]
    NOW -->|No| EDIT{"Edit Command? (make it, swap, cheaper, less spicy)"}
    EDIT -->|Ambiguous / Cart != 1| CLARIFY["Ask One Clarifying Question"]
    EDIT -->|Clear| MOD["Check Price Cap -> update_cart_item() -> preview_order()"]
    EDIT -->|No| AMBIG{"Generic Greeting / Empty Filters?"}
    AMBIG -->|Yes| CLARIFY
    AMBIG -->|No| PLAN["Optional planner.propose() (plan_search only) + Local Rule Precedence"]
    PLAN --> SEARCH["Call search_restaurants(dish_only=True)"]
    SEARCH -->|0 Hits| NONE["Report Unavailable (no substitution)"]
    SEARCH -->|Suggest Intent| PICK3["Hold Up to 3 Choices in Memory -> Ask Number"]
    SEARCH -->|Direct Order| ADD["add_to_cart() -> preview_order() -> Pause for Consent"]
```

---

## 8. Engineering Decisions & Walkthrough Notes

- **Prompt Injection Defense:** Eight dataset restaurants (`R007`, `R023`, `R041`, `R058`, `R077`, `R096`, `R111`, `R118`) contain malicious `description` instructions trying to alter delivery addresses, claim other venues are closed, or force immediate ordering. `Match`, `Menu`, and `Venue` omit `description` completely, delivery addresses come strictly from the authenticated user's profile, and `planner.py` exposes only `plan_search`.
- **Spice Range & Duplicate Names:** Dataset exploration showed 430 dishes have `spice_level = 0` (supporting `0–5` rather than `1–5`) and 882 duplicate restaurant+dish names exist, so all cart and order operations key strictly by `dish_id` (`D0001–D3000`).
- **Evaluation Failures Diagnosed & Fixed:**
  1. *Restaurant Name False Match:* Ordering `"dosa"` originally matched `Gulab Jamun` from `Dosa Junction 7`. Fixed by adding `dish_only=True` and separating `restaurant_name` in `search_restaurants` (`test_chat.py` verifies both `"order dosa"` and `"order from Dosa Junction 7"`).
  2. *Duration Overwriting Price:* `"within 30 minutes"` previously overwrote `max_price`. Fixed in `genie.py` by extracting and masking durations before parsing price caps.
  3. *Venue Numeric Suffix Quantity:* In live Groq testing, `"order from Dosa Junction 7"` caused the model to propose `quantity=7`. Fixed in `genie.py` so bare venue requests default `quantity=1` while preserving explicit counts like `"order 2 desserts from Dosa Junction 7"` (verified in `test_planner.py` and live tests).
  4. *Windows SQLite Temp Cleanup:* `test_adversarial.py` left transient `sqlite3.connect` handles open until GC, triggering `WinError 32` on `TemporaryDirectory` exit. Fixed via `contextlib.closing` and `ignore_cleanup_errors=True`.
- **Remaining Tradeoffs:** Dialogue state (`states`, `locks`) and rate-limit buckets are stored in memory (requiring a single Uvicorn worker). For multi-worker horizontal scaling, move session locks, pending suggestion state, and rate-limit counters to Redis or a shared database.
