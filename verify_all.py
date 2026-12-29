"""Run all regressions against a disposable local server. --browser adds UI tests."""
import argparse
import os
import socket
import subprocess
import sys
import tempfile
import time
from pathlib import Path
import httpx

parser=argparse.ArgumentParser()
parser.add_argument("--browser",action="store_true")
args=parser.parse_args()
root=Path(__file__).resolve().parent
with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as folder:
    env=os.environ.copy()
    for name in ("MODEL_KEY","GROQ_API_KEY","PUBLIC_DEMO","MCP_BASE_URL","MODEL_MAX_CALLS_PER_HOUR"):
        env.pop(name,None)
    with socket.socket() as sock:
        sock.bind(("127.0.0.1",0))
        port=sock.getsockname()[1]
    py_path = str(root) + (os.pathsep + env["PYTHONPATH"] if env.get("PYTHONPATH") else "")
    env.update(TWIGGY_DB=str(Path(folder)/"test.db"),BASE_URL=f"http://127.0.0.1:{port}",MCP_BASE_URL=f"http://127.0.0.1:{port}",PYTHONIOENCODING="utf-8",PYTHONPATH=py_path)
    with open(Path(folder)/"server.log","w",encoding="utf8") as log:
        server=subprocess.Popen([sys.executable,"-m","uvicorn","main:app","--port",str(port)],cwd=root,env=env,stdout=log,stderr=log)
        try:
            with httpx.Client(base_url=env["BASE_URL"],trust_env=False) as c:
                for _ in range(150):
                    if server.poll() is not None:raise RuntimeError("Server exited")
                    try:
                        if c.get("/healthz").status_code==200:break
                    except httpx.HTTPError:pass
                    time.sleep(.1)
                else:raise RuntimeError("Server startup timeout")
            checks=["tests/test_flow.py","tests/test_chat.py","tests/test_planner.py","tests/test_provider_flow.py","tests/test_groups.py","tests/test_adversarial.py","tests/test_generalization.py","tests/test_conversational_allergies.py","smoke_remote.py"]
            if args.browser:checks+=["tests/test_ui.py","tests/test_group_ui.py"]
            for check in checks:
                subprocess.run([sys.executable,str(root/check)],cwd=folder,env=env,check=True)
            subprocess.run([sys.executable,str(root/"evals.py"),"--checkout","--label","ci"],cwd=folder,env=env,check=True)
            print("All regression and end-to-end evaluation checks passed. Temporary database and reports removed.")
        finally:
            server.terminate()
            try:server.wait(timeout=15)
            except subprocess.TimeoutExpired:
                server.kill()
                server.wait()
