# Test Suite Index

All regression, adversarial, generalization, conversational allergy, and browser UI test scripts live in `tests/`. Run the full isolated suite from the repository root using [verify_all.py](../verify_all.py):

```powershell
# All backend, MCP, agent, allergy, and 40-intent CI eval checks
.\.venv\Scripts\python.exe -X utf8 verify_all.py

# Include Playwright desktop/mobile and two-browser group UI checks
.\.venv\Scripts\python.exe -X utf8 verify_all.py --browser
```

## Suites

| File | Coverage |
|---|---|
| [test_flow.py](test_flow.py) | Auth (`401`, signup/login), MCP schemas, all 8 injected venues, safety rejections, isolation, lifecycle, `>₹2,000` flow |
| [test_chat.py](test_chat.py) | Multi-turn budget conflicts, preference memory (`my usual`), Hinglish, venue vs dish matching, numbered suggestions |
| [test_planner.py](test_planner.py) | Mocked provider boundary (`plan_search` only), token/cost tracking, fault fallback, venue numeric suffix guard |
| [test_provider_flow.py](test_provider_flow.py) | Simulated provider through HTTP `/api/chat`, loopback MCP preview/consent, and `http_429` fallback |
| [test_groups.py](test_groups.py) | Group creation, privacy, city mismatch, intersecting restrictions, host-only import, participant revalidation, `meal_at()` |
| [test_adversarial.py](test_adversarial.py) | `413` body cap, invalid quantities, expired/reused confirmation IDs, concurrent checkout race, `₹2,000`/`₹2,001` boundary, lifecycle |
| [test_generalization.py](test_generalization.py) | 34 scenarios (`G01`–`G34`) beyond `data/intents.json` verified against raw JSON metadata |
| [test_conversational_allergies.py](test_conversational_allergies.py) | 29 checks (`CA01`–`CA30`) for EN/Hinglish allergy declarations, direct MCP blocking, unsupported allergens, groups, and real server restart survival |
| [test_ui.py](test_ui.py) | Playwright desktop (`1440×900`) & mobile (`390×844`) checkout, cancellation, and deduplicated SSE `Order update:` chat entries |
| [test_group_ui.py](test_group_ui.py) | Playwright two-browser group invitation link, guest restriction/import guards, and host checkout |

Individual tests can also be executed directly against a running server (or standalone for `test_planner.py`, `test_provider_flow.py`, and `test_adversarial.py`):

```powershell
.\.venv\Scripts\python.exe -X utf8 tests/test_planner.py
```
