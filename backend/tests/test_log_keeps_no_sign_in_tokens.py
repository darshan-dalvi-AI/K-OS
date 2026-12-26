"""The server log must not hold anything a person could sign in with.

Found on the live server: httpx logs every address it calls, and Google's
token check carries the whole sign-in token in the address.

Run in a fresh process: pytest sets up logging of its own, which hides the
problem from a test running inside it.
"""
import os
import subprocess
import sys
from pathlib import Path

RUN = """
import logging, httpx
import app.main
with httpx.Client(transport=httpx.MockTransport(lambda r: httpx.Response(200, json={}))) as c:
    c.get("https://oauth2.googleapis.com/tokeninfo", params={"id_token": "SECRET-TOKEN"})
logging.getLogger("k-os").info("ordinary line")
logging.getLogger("httpx").warning("httpx problem")
"""


def test_addresses_called_are_not_logged(tmp_path):
    env = {**os.environ, "DATABASE_URL": f"sqlite:///{tmp_path}/t.db"}
    r = subprocess.run([sys.executable, "-c", RUN], cwd=Path(__file__).resolve().parents[1], env=env,
                       capture_output=True, text=True, timeout=120)
    log = r.stdout + r.stderr
    assert r.returncode == 0, log[-800:]
    assert "SECRET-TOKEN" not in log
    assert "ordinary line" in log and "httpx problem" in log, "everything else is still logged"
