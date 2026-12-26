"""Single-worker portable entry point for a public HTTPS deployment."""
import os
import re
import uvicorn

port=int(os.getenv("PORT","8080"))
if os.getenv("PUBLIC_DEMO")=="1":
    host=os.getenv("PUBLIC_HOST","")
    if not host or not re.fullmatch(r"[a-zA-Z0-9.-]+",host):
        raise SystemExit("PUBLIC_HOST must be the exact public DNS hostname, without scheme or path")
    os.environ.setdefault("MODEL_MAX_CALLS_PER_HOUR","180")
os.environ.setdefault("MCP_BASE_URL",f"http://127.0.0.1:{port}")
if os.getenv("GROQ_API_KEY") and not os.getenv("MODEL_KEY"):
    os.environ["MODEL_KEY"]=os.environ["GROQ_API_KEY"]
    os.environ.setdefault("MODEL_URL","https://api.groq.com/openai/v1/chat/completions")
    os.environ.setdefault("MODEL_NAME","openai/gpt-oss-20b")
    os.environ.setdefault("INPUT_USD_PER_M","0.17")
    os.environ.setdefault("OUTPUT_USD_PER_M","0.36")
if __name__=="__main__":
    print("Twiggy demo • model planning "+("enabled" if os.getenv("MODEL_KEY") else "disabled"),flush=True)
    uvicorn.run("main:app",host="0.0.0.0",port=port,workers=1,log_level="warning")
