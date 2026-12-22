"""Run the examples of docs pages on recorded responses and compare the output.

Usage: python docs/check_examples.py PAGE.md [PAGE.md ...]

Each ``python`` block runs. A ``python`` or ``bash`` block with a ``text`` block
right after it must print that text. No request leaves the machine.
"""
import contextlib
import io
import json
import os
import re
import subprocess
import sys
import tempfile
from pathlib import Path

import requests

RECORDED = json.loads(Path(__file__).with_name("fixtures").joinpath("responses.json").read_text("utf-8"))
BLOCK = re.compile(r"^```(python|bash)\n(.*?)^```$(\n\n```text\n(.*?)^```$)?", re.M | re.S)


def replay(session, method, url, params=None, json=None, **kwargs):
    query = params or (json or {}).get("variables")
    for entry in RECORDED:
        if entry["url"] == url and entry["query"] == query:
            response = requests.Response()
            response.status_code = entry["status"]
            response._content = __import__("json").dumps(entry["body"]).encode()
            response.url = url
            return response
    # SystemExit passes the harvesters' "except Exception" retry loops.
    sys.exit(f"no recorded response for {url} {query}")


requests.Session.request = replay
failed = ran = 0
for page in [Path(p).resolve() for p in sys.argv[1:]]:
    for language, code, has_output, expected in BLOCK.findall(page.read_text("utf-8")):
        if language == "bash" and not has_output:
            continue
        ran += 1
        with tempfile.TemporaryDirectory() as tmp, contextlib.chdir(tmp):
            if language == "bash":
                path = f"{Path(sys.executable).parent}{os.pathsep}{os.environ['PATH']}"
                output = subprocess.run(code, shell=True, capture_output=True, text=True,
                                        env={**os.environ, "PATH": path}).stdout
            else:
                buffer = io.StringIO()
                try:
                    with contextlib.redirect_stdout(buffer):
                        exec(code, {"__name__": "__main__"})
                except Exception as exc:
                    buffer.write(f"{type(exc).__name__}: {exc}")
                    has_output = True
                output = buffer.getvalue()
        if has_output and output.strip() != expected.strip():
            failed += 1
            print(f"FAIL {page.name}\n--- expected\n{expected}--- got\n{output}")
print(f"{ran} examples, {failed} failed")
sys.exit(1 if failed or not ran else 0)
