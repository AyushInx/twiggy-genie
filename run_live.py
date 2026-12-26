"""Local Windows/Linux launcher. Never writes the API key to disk."""

import asyncio
import getpass
import os
import sys
import warnings

import uvicorn

from planner import propose

GROQ_URL = "https://api.groq.com/openai/v1/chat/completions"
GROQ_MODEL = "openai/gpt-oss-20b"


def configure():
    key = os.getenv("GROQ_API_KEY", "").strip()
    if not key:
        if not sys.stdin.isatty():
            raise SystemExit(
                "Run in an interactive terminal or set GROQ_API_KEY in this process."
            )
        with warnings.catch_warnings():
            warnings.simplefilter("error", getpass.GetPassWarning)
            try:
                key = getpass.getpass("Groq key (hidden, this session only): ").strip()
            except getpass.GetPassWarning:
                raise SystemExit(
                    "Could not hide input. Use an interactive terminal."
                ) from None
    if not key or not key.isascii() or any(c.isspace() for c in key):
        raise SystemExit("Missing or malformed key.")
    os.environ.update(
        MODEL_KEY=key,
        MODEL_NAME=GROQ_MODEL,
        MODEL_URL=GROQ_URL,
        INPUT_USD_PER_M="0.17",
        OUTPUT_USD_PER_M="0.36",
    )


async def check():
    meta = {}
    filters = await propose(
        "Please find two portions of dosa under 600 rupees within 40 minutes.", meta
    )
    if meta.get("mode") != "model":
        raise SystemExit(
            "Planner unavailable: "
            + meta.get("reason", "unknown")
            + ". No server started. See README."
        )
    print(
        "Validated tool response from",
        meta.get("model"),
        "usage",
        meta.get("input_tokens", "?"),
        "in /",
        meta.get("output_tokens", "?"),
        "out",
    )
    if "dosa" not in filters.query.lower() or filters.quantity != 2:
        raise SystemExit(
            "Tool arguments did not preserve the requested dish and quantity. Check the model before continuing."
        )


if __name__ == "__main__":
    configure()
    asyncio.run(check())
    print("Open http://127.0.0.1:8765 • Ctrl+C stops the server")
    uvicorn.run("main:app", host="127.0.0.1", port=8765, log_level="warning")
