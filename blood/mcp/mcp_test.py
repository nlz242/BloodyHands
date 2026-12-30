"""Runs the program's `mcp` command, which the model uses, against fake servers on this computer.

    blood build bloodyhands.main -o OUT && python mcp/mcp_test.py OUT

The cases follow upstream's tests/test_mcp*.py.
"""
from __future__ import annotations

import json
import os
import re
import signal
import subprocess
import sys
import tempfile
import threading
import time
import traceback
import urllib.parse
import urllib.request
from concurrent.futures import ThreadPoolExecutor
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

EXE = str(Path(sys.argv[1]).resolve())
WINDOWS = os.name == "nt"

STDIO = r'''
import json, os, sys, time
from pathlib import Path

def send(m):
    sys.stdout.buffer.write((json.dumps(m) + "\n").encode())
    sys.stdout.flush()

here = Path(__file__)
with open(here.with_suffix(".starts"), "a") as f: f.write("x")
time.sleep(float(os.environ.get("START_DELAY", 0)))
print("starting up", file=sys.stderr)
print("not a message")
if "die" in sys.argv: sys.exit(3)
n = 0
for line in sys.stdin:
    m = json.loads(line)
    method, params = m.get("method"), m.get("params") or {}
    def answer(**fields): send({"jsonrpc": "2.0", "id": m["id"], **fields})
    def text(t, **more): answer(result={"content": [{"type": "text", "text": t}], **more})
    if method == "initialize":
        answer(result={"protocolVersion": params["protocolVersion"], "capabilities": {"tools": {}}})
    elif method == "tools/list" and "loop" in sys.argv:
        answer(result={"tools": [], "nextCursor": "same"})
    elif method == "tools/list" and not params.get("cursor"):
        answer(result={"nextCursor": "2", "tools": [{"name": "echo", "description": "Say it back.\nSecond line.",
            "inputSchema": {"type": "object", "required": ["text"]}}]})
    elif method == "tools/list":
        answer(result={"tools": [{"name": "fail", "description": "Always fails."}]})
    elif method == "tools/call":
        name, args = params["name"], params.get("arguments") or {}
        n += 1
        if name == "echo":
            send({"jsonrpc": "2.0", "method": "notifications/message", "params": {"data": "working"}})
            send({"jsonrpc": "2.0", "id": "srv-1", "method": "roots/list"})
            asked = json.loads(sys.stdin.readline())
            text(f"{args.get('text')} | {asked['error']['code']} | {os.environ.get('FAKE_TOKEN')} | {sys.argv[1:]}")
        elif name == "fail": text("it broke", isError=True)
        elif name == "where": text(f"{os.getpid()} {n} {os.getcwd()}")
        elif name == "big": text("é" * 300000 + str(len(args["text"])))
        elif name == "crash": os._exit(1)
        elif name == "slow":
            here.with_suffix(".busy").touch()
            time.sleep(2)
            text(f"{os.getpid()} {n} slow")
        else: answer(error={"code": -32602, "message": "Unknown tool: " + name})
'''


class Home:
    """A settings folder with servers, and the program run in it."""

    def __init__(self, tmp: Path, **servers):
        self.dir, self.tmp, self.env = tmp / "home é", tmp, {}
        self.dir.mkdir()
        self.set(**servers)

    def set(self, **servers):
        (self.dir / "settings.json").write_text(json.dumps({"mcp_servers": servers}), encoding="utf-8")

    def start(self, *args: str, cwd: Path | None = None) -> subprocess.Popen:
        env = {**os.environ, "BLOODYHANDS_HOME": str(self.dir), "BLOODYHANDS_NO_BROWSER": "1", **self.env}
        return subprocess.Popen([EXE, "mcp", *args], env=env, cwd=cwd or self.tmp, stdin=subprocess.PIPE,
                                stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, encoding="utf-8")

    def run(self, *args: str, cwd: Path | None = None, given: str = "") -> tuple[int, str, str]:
        p = self.start(*args, cwd=cwd)
        out, err = p.communicate(given, timeout=60)
        return p.returncode, out, err

    def tokens(self) -> dict:
        return json.loads((self.dir / "mcp-oauth.json").read_text(encoding="utf-8"))


def fake(tmp: Path, *args: str, **more) -> dict:
    script = tmp / "fake server.py"
    if not script.exists():
        script.write_text(STDIO, encoding="utf-8")
    return {"command": sys.executable, "args": [str(script), *args], **more}


def stdio_tools_and_calls(tmp: Path):
    h = Home(tmp, files=fake(tmp, "a b", 'q"%PATH%', env={"FAKE_TOKEN": "${MY_SECRET}!"}))
    h.env["MY_SECRET"] = "secret-1"
    assert h.run("tools", "files")[:2] == (0, "echo  Say it back.\nfail  Always fails.\n"), h.run("tools", "files")
    code, out, _ = h.run("tools", "files", "echo")
    assert code == 0 and "Second line." in out and '"required": [\n  "text"\n ]' in out, out
    assert "it has: echo, fail" in h.run("tools", "files", "nope")[2]
    assert [t["name"] for t in json.loads(h.run("tools", "files", "--json")[1])] == ["echo", "fail"]
    want = "hé | -32601 | secret-1! | " + repr(["a b", 'q"%PATH%']) + "\n"
    assert h.run("call", "files", "echo", '{"text": "hé"}') == (0, want, ""), h.run("call", "files", "echo", '{}')
    assert h.run("call", "files", "echo", "-", given='{"text": "piped"}')[1].startswith("piped |")
    assert h.run("call", "files", "fail")[:2] == (1, "it broke\n")
    assert "files: Unknown tool: nope" in h.run("call", "files", "nope")[2]
    assert h.run("call", "files", "echo", "[1]")[0] == 2 and h.run("call", "files", "echo", "{no")[0] == 2
    big = h.run("call", "files", "big", "-", given=json.dumps({"text": "y" * 500000}))[1]
    assert big == "é" * 300000 + "500000\n", big[-50:]
    assert h.run("tools", "other")[0] == 2 and h.run("list")[1].startswith("files  ")


def a_server_that_fails_says_why(tmp: Path):
    h = Home(tmp, gone={"command": str(tmp / "no-such")}, dies=fake(tmp, "die"), loops=fake(tmp, "loop"),
             kept=fake(tmp, "die", persistent=True), slow=fake(tmp))
    code, _, err = h.run("tools", "gone")
    assert code == 1 and "gone: could not start" in err, err
    for name in ("dies", "kept"):
        code, _, err = h.run("tools", name)
        assert code == 1 and "the server stopped (exit status 3)" in err and "starting up" in err, err
    assert "repeated tools/list cursor" in h.run("tools", "loops")[2]
    err = h.run("call", "slow", "slow", "--timeout", "0.5")[2]
    assert "slow: no answer from the server in 0.5 seconds" in err, err


def where(h: Home, cwd: Path, name="kept") -> tuple[str, int, str]:
    code, out, err = h.run("call", name, "where", cwd=cwd)
    assert code == 0, err
    pid, n, folder = out.strip().split(" ", 2)
    return pid, int(n), folder


def persistent_servers(tmp: Path):
    h = Home(tmp, kept=fake(tmp, persistent=True))
    one, two = tmp / "one", tmp / "two"
    (one / "sub").mkdir(parents=True)
    (one / ".git").mkdir()
    two.mkdir()
    h.env["START_DELAY"] = "1"
    first = [h.start("call", "kept", "where", cwd=one) for _ in range(3)]       # at the same time: one server
    answers = sorted(p.communicate(timeout=60)[0].split(" ", 2) for p in first)
    assert len({a[0] for a in answers}) == 1 and sorted(a[1] for a in answers) == ["1", "2", "3"], answers
    assert (tmp / "fake server.starts").read_text() == "x"
    pid, n, folder = where(h, one / "sub")
    assert (pid, n) == (answers[0][0], 4) and Path(folder).samefile(one)
    other, _, folder = where(h, two)
    assert other != pid and Path(folder).samefile(two)
    # Another account must not read the secret, and a call without it gets nothing.
    files = [p for p in (h.dir / "mcp").glob("*.json")]
    assert len(files) == 2 and (WINDOWS or all(p.stat().st_mode & 0o77 == 0 for p in files))
    # A call waits while another one runs.
    slow = h.start("call", "kept", "slow", cwd=one)
    end = time.monotonic() + 20
    while not (tmp / "fake server.busy").exists():
        assert time.monotonic() < end
        time.sleep(0.02)
    assert where(h, one)[:2] == (pid, 6) and slow.communicate(timeout=20)[0].startswith(f"{pid} 5")
    assert "Unknown tool" in h.run("call", "kept", "nope", cwd=one)[2] and where(h, one)[0] == pid
    # After a crash in a call or between calls, the next call has a new server.
    assert "the server stopped" in h.run("call", "kept", "crash", cwd=one)[2]
    again, n, _ = where(h, one)
    assert again != pid and n == 1
    for server in (again, other):
        os.kill(int(server), signal.SIGTERM if WINDOWS else signal.SIGKILL)
    last, n, _ = where(h, one)
    assert last != again and n == 1
    os.kill(int(last), signal.SIGTERM if WINDOWS else signal.SIGKILL)
    end = time.monotonic() + 10
    while list((h.dir / "mcp").glob("*.json")):                                 # nothing is left running
        assert time.monotonic() < end, "a process kept a dead server"
        time.sleep(0.1)


class Quiet(BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass

    def body(self) -> bytes:
        return self.rfile.read(int(self.headers["Content-Length"]))

    def send(self, status, body: object = None, **headers):
        raw = body if isinstance(body, bytes) else json.dumps(body).encode() if body is not None else b""
        self.send_response(status)
        for k, v in {"Content-Type": "application/json", **{k.replace("_", "-"): v for k, v in headers.items()}}.items():
            for one in v if isinstance(v, list) else [v]:
                self.send_header(k, one)
        self.send_header("Content-Length", str(len(raw)))
        self.end_headers()
        self.wfile.write(raw)


def serve(handler) -> tuple[ThreadingHTTPServer, str]:
    httpd = ThreadingHTTPServer(("127.0.0.1", 0), handler)
    httpd.daemon_threads = True
    threading.Thread(target=httpd.serve_forever, daemon=True).start()
    return httpd, f"http://127.0.0.1:{httpd.server_address[1]}"


def http_servers(tmp: Path):
    seen, release = [], threading.Event()

    class Handler(Quiet):
        def do_POST(self):
            m = json.loads(self.body())
            seen.append((self.path, m.get("method"), dict(self.headers)))
            if self.path.startswith("/moved"):
                return self.send(307, Location="/elsewhere")
            if self.headers.get("Authorization") != "Bearer tok-9":
                return self.send(401, {"error": "no"})
            if m["method"] == "initialize":
                return self.send(200, {"id": m["id"], "result": {"protocolVersion": "2025-03-26"}}, Mcp_Session_Id="s-1")
            if "id" not in m:
                return self.send(202)
            if m["method"] == "tools/list":
                return self.send(200, {"id": m["id"], "result": {"tools": [{"name": "search"}]}})
            self.send_response(200)
            self.send_header("Content-Type", "text/event-stream")
            self.end_headers()
            if m["params"]["name"] != "silent":
                for e in ({"method": "notifications/progress"}, {"id": 999, "result": {}},
                          {"id": m["id"], "result": {"content": [{"type": "text", "text": "found"}]}}):
                    self.wfile.write(f"event: message\ndata: {json.dumps(e)}\n\n".encode())
            self.wfile.flush()
            release.wait(20)                                                    # the stream stays open

    httpd, base = serve(Handler)
    headers = {"Authorization": "Bearer ${DOCS_TOKEN}"}
    h = Home(tmp, docs={"url": f"{base}/mcp", "headers": headers}, moved={"url": f"{base}/moved", "headers": headers},
             off={"url": "http://127.0.0.1:9/mcp"})
    code, _, err = h.run("tools", "docs")
    assert code == 1 and "docs: the server answered HTTP 401" in err and "Sign in" not in err, err
    h.env["DOCS_TOKEN"] = "tok-9"
    assert h.run("tools", "docs")[:2] == (0, "search  \n"), h.run("tools", "docs")
    began = time.monotonic()
    assert h.run("call", "docs", "search")[:2] == (0, "found\n")
    assert time.monotonic() - began < 10
    assert "no answer from the server in 0.5 seconds" in h.run("call", "docs", "silent", "--timeout", "0.5")[2]
    last = seen[-1][2]
    assert last["Mcp-Session-Id"] == "s-1" and last["MCP-Protocol-Version"] == "2025-03-26", last
    err = h.run("tools", "moved")[2]
    assert "redirected (HTTP 307) to /elsewhere;" in err and not any(p == "/elsewhere" for p, _, _ in seen), err
    assert "could not reach http://127.0.0.1:9/mcp" in h.run("tools", "off")[2]
    release.set()
    httpd.shutdown()


def signing_in(tmp: Path):
    state = {"issued": 0, "refresh": True, "visits": 0}
    valid, forms, registered = set(), [], []

    class Handler(Quiet):
        def do_GET(self):
            at = self.path
            if at == "/.well-known/oauth-protected-resource/mcp":
                return self.send(200, {"authorization_servers": [base + "/oauth"], "scopes_supported": ["mcp"]})
            if at == "/.well-known/oauth-authorization-server/oauth":
                return self.send(200, {"issuer": base + "/oauth", "authorization_endpoint": base + "/authorize",
                                       "token_endpoint": base + "/token", "registration_endpoint": base + "/reg",
                                       "code_challenge_methods_supported": ["S256"]})
            if at.startswith("/authorize?"):
                state["visits"] += 1
                q = dict(urllib.parse.parse_qsl(at.split("?", 1)[1]))
                assert q["code_challenge_method"] == "S256" and q["resource"] == base + "/mcp"
                back = urllib.parse.urlencode({"code": "code 1+é", "state": q["state"]})
                return self.send(302, Location=f"{q['redirect_uri']}?{back}")
            self.send(404, {})

        def do_POST(self):
            raw = self.body()
            if self.path == "/reg":
                registered.append(json.loads(raw))
                return self.send(201, {"client_id": "client-1"})
            if self.path == "/token":
                form = dict(urllib.parse.parse_qsl(raw.decode()))
                forms.append(form)
                if form["grant_type"] == "refresh_token" and not state["refresh"]:
                    return self.send(400, {"error": "invalid_grant"})
                state["issued"] += 1
                n = state["issued"]
                valid.add(f"tok-{n}")
                return self.send(200, {"access_token": f"tok-{n}", "refresh_token": f"rt-{n}", "expires_in": 3600})
            m = json.loads(raw)
            if (self.headers.get("Authorization") or "").removeprefix("Bearer ") not in valid:
                where = f'Bearer resource_metadata="{base}/.well-known/oauth-protected-resource/mcp", scope="mcp"'
                return self.send(401, {"error": "invalid_token"}, WWW_Authenticate=['Basic realm="tools"', where])
            if m["method"] == "initialize":
                return self.send(200, {"id": m["id"], "result": {"protocolVersion": "2025-06-18"}})
            if "id" not in m:
                return self.send(202)
            self.send(200, {"id": m["id"], "result": {"tools": [{"name": "search", "description": "Search."}]}})

    httpd, base = serve(Handler)
    h = Home(tmp, docs={"url": f"{base}/mcp"})

    def with_browser(*args: str) -> tuple[int, str, str]:
        """Runs a command that asks for a sign-in, and visits its link as the person's browser would."""
        p = h.start(*args)
        err = ""
        for line in p.stderr:
            err += line
            if found := re.match(r"http\S+", line):
                assert b"You can close this tab" in urllib.request.urlopen(found[0], timeout=10).read()
                break
        out, rest = p.communicate(timeout=30)
        return p.returncode, out, err + rest

    h.env["FREEHAND_MCP_AUTOLOGIN"] = "0"
    err = h.run("tools", "docs")[2]
    assert "mcp login docs`" in err and not registered, err
    del h.env["FREEHAND_MCP_AUTOLOGIN"]

    code, out, err = with_browser("tools", "docs")                              # the first call signs in
    assert (code, out) == (0, "search  Search.\n") and "Sign in to docs in your browser" in err, err
    assert registered[0]["token_endpoint_auth_method"] == "none" and registered[0]["scope"] == "mcp"
    assert forms[0]["grant_type"] == "authorization_code" and forms[0]["code"] == "code 1+é"
    assert forms[0]["code_verifier"] and forms[0]["resource"] == base + "/mcp"
    path = h.dir / "mcp-oauth.json"
    assert WINDOWS or path.stat().st_mode & 0o77 == 0
    assert h.run("tools", "docs")[0] == 0 and state["issued"] == 1              # the saved token is used
    assert "(signed in)" in h.run("list")[1]

    saved = h.tokens()
    saved["docs"]["expires_at"] = 1                                             # renewed before the call
    path.write_text(json.dumps(saved))
    both = [h.start("tools", "docs") for _ in range(3)]                         # by one of them only
    assert all(p.communicate(timeout=30)[0] == "search  Search.\n" for p in both)
    assert forms[1:] == [{"grant_type": "refresh_token", "refresh_token": "rt-1", "client_id": "client-1",
                          "resource": base + "/mcp"}], forms[1:]
    valid.discard("tok-2")                                                      # refused early: one renewal, one retry
    assert h.run("tools", "docs")[0] == 0 and h.tokens()["docs"]["access_token"] == "tok-3"
    valid.clear()
    state["refresh"] = False                                                    # it cannot be renewed: sign in again
    assert with_browser("tools", "docs")[0] == 0 and h.tokens()["docs"]["access_token"] == "tok-4"
    assert with_browser("login", "docs")[0] == 0 and h.tokens()["docs"]["access_token"] == "tok-5"
    h.set(docs={"url": f"{base}/mcp/other"})                                    # made for another address
    assert "(signed in)" not in h.run("list")[1]
    h.set(docs={"url": f"{base}/mcp", "headers": {"authorization": "Bearer mine"}})
    valid.add("mine")
    assert h.run("tools", "docs")[0] == 0 and h.run("login", "docs")[0] == 1
    assert state["visits"] == 3                                                 # this test's own, not a real browser's
    httpd.shutdown()


def from_bash_as_the_model_does(tmp: Path):
    h = Home(tmp, files=fake(tmp))
    command = re.search(r"usage: (.+?) tools SERVER", h.run("oops")[2])[1]
    bash = r"C:\Program Files\Git\bin\bash.exe" if WINDOWS else "bash"
    line = command + r""" call files echo '{"text": "/usr/x a=/c/y \"q\" é"}'"""
    p = subprocess.run([bash, "-lc", line], env={**os.environ, "BLOODYHANDS_HOME": str(h.dir)}, cwd=tmp, timeout=60,
                       capture_output=True, encoding="utf-8")
    assert p.stdout.startswith('/usr/x a=/c/y "q" é | -32601'), (line, p.stdout, p.stderr)


def the_settings_page_checks_a_server(tmp: Path):
    h = Home(tmp, files=fake(tmp), dies=fake(tmp, "die"))
    assert h.run("_check", "files")[0] == 0 and h.run("_check", "dies")[0] == 0
    read = lambda n: json.loads((h.dir / f"mcp/{n}.check.json").read_text(encoding="utf-8"))
    assert read("files") == {"tools": ["echo: Say it back.", "fail: Always fails."]}, read("files")
    assert "the server stopped" in read("dies")["problem"]


CASES = [stdio_tools_and_calls, a_server_that_fails_says_why, persistent_servers, http_servers, signing_in,
         from_bash_as_the_model_does, the_settings_page_checks_a_server]


def one(case) -> str:
    with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as tmp:
        try:
            case(Path(tmp).resolve())
        except Exception:                                                       # shown with the case's name
            return traceback.format_exc()
    return ""


if __name__ == "__main__":
    with ThreadPoolExecutor() as pool:
        results = list(pool.map(one, CASES))
    for case, problem in zip(CASES, results):
        print(("FAIL " if problem else "ok   ") + case.__name__.replace("_", " ") + (f"\n{problem}" if problem else ""))
    sys.exit(any(results))
