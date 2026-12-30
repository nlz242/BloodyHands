"""Opens pages of a server on this computer as the Preview page does, with the browser that is installed here.

    blood build bloodyhands.main -o OUT && python preview/preview_test.py OUT
"""
from __future__ import annotations

import os
import subprocess
import sys
import tempfile
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

EXE = str(Path(sys.argv[1]).resolve())
PAGE = b"""<!doctype html><body style="margin:0"><input style="width:300px;height:80px"
 onclick="fetch('/clicked')" oninput="fetch('/typed?' + encodeURIComponent(this.value))">"""
seen: list[str] = []


class Site(BaseHTTPRequestHandler):
    def do_GET(self):
        seen.append(self.path)
        self.send_response(200)
        self.send_header("Content-Type", "text/html")
        self.send_header("Content-Length", str(len(PAGE)))
        self.end_headers()
        # The page is there before anything is on it, as on a busy computer: what is clicked by then is lost.
        self.wfile.write(PAGE[:15])
        self.wfile.flush()
        time.sleep(0.5)
        self.wfile.write(PAGE[15:])

    def log_message(self, *args):
        pass


def look(home: str, port: int) -> subprocess.CompletedProcess:
    return subprocess.run([EXE, "--look", f"http://127.0.0.1:{port}/"], capture_output=True, encoding="utf-8",
                          timeout=90, env={**os.environ, "BLOODYHANDS_HOME": home})


server = ThreadingHTTPServer(("127.0.0.1", 0), Site)
threading.Thread(target=server.serve_forever, daemon=True).start()
with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as home:
    # Twice, because the second one finds what the first left behind.
    for _ in range(2):
        seen.clear()
        got = look(home, server.server_port)
        assert got.returncode == 0 and got.stdout.split() == ["800", "600", "400.0"], (got.stdout, got.stderr)
        assert {"/", "/clicked", "/typed?a", "/typed?a%20"} <= set(seen), seen
    server.shutdown()
    server.server_close()
    got = look(home, server.server_port)
    assert got.returncode == 1 and "Is the server running?" in got.stdout, (got.stdout, got.stderr)
print("ok preview")
