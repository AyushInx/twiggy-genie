# Evaluation Reports Index

All generated 40-intent evaluation reports from [evals.py](../evals.py) are organized here without altering their contents or metrics.

- **`offline/`** — Current offline deterministic end-to-end reports (default target when `evals.py` runs without `--live`):
  - [results-e2e-phase7f-summary.json](offline/results-e2e-phase7f-summary.json) · [results-e2e-phase7f.json](offline/results-e2e-phase7f.json) (`34/40`, `6` catalogue `NO_MATCH`, `0` violations, `17/17` checkouts)
- **`live/`** — Live LLM evaluation reports (default target when `evals.py --live` runs):
  - [results-live-phase3-summary.json](live/results-live-phase3-summary.json) · [results-live-phase3.json](live/results-live-phase3.json) (Groq `openai/gpt-oss-20b`, `34` model / `0` fallback / `6` local, `$0.0043382`)
  - [results-live-e2e-phase6-summary.json](live/results-live-e2e-phase6-summary.json) · [results-live-e2e-phase6.json](live/results-live-e2e-phase6.json) (Groq E2E quota-limited: `2` model / `32` `http_429` fallback / `6` local, `17/17` checkouts)
- **`historical/`** — Earlier baselines and superseded runs preserved verbatim:
  - [results-e2e-final-hardening-summary.json](historical/results-e2e-final-hardening-summary.json) · [results-e2e-final-hardening.json](historical/results-e2e-final-hardening.json)
  - [results-e2e-phase6-summary.json](historical/results-e2e-phase6-summary.json) · [results-e2e-phase6.json](historical/results-e2e-phase6.json)
  - [results-e2e-summary.json](historical/results-e2e-summary.json) · [results-e2e.json](historical/results-e2e.json)
  - [results-summary.json](historical/results-summary.json) · [results.json](historical/results.json)
  - [results-live-summary.json](historical/results-live-summary.json) · [results-live.json](historical/results-live.json)

## Reproducing Reports

```powershell
# Offline end-to-end run -> writes to evaluations/offline/
.\.venv\Scripts\python.exe -X utf8 evals.py --checkout --label my-offline-run

# Live model end-to-end run -> writes to evaluations/live/
.\.venv\Scripts\python.exe -X utf8 evals.py --checkout --live --delay 12 --label my-live-run
```

Partial live runs (`*-partial.json`) are excluded by `.gitignore`. Full CI regression runs (`verify_all.py --browser`) execute `evals.py` inside a disposable temporary directory so existing reports here are never overwritten.
