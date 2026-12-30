"""Runs the Python agent and the Blood agent on the same scripted sessions and compares what they did.

    blood build compare.main -o OUT && python compare/compare.py OUT [NAME...]

Each scenario starts upstream's fake Responses API (tests/fakes.py), gives both agents an equal session folder, and
compares every request, the transcript, the counters, the journal's events and the files the commands wrote.
Upstream's own code and prompt are used as they are, so a merge that changes them shows up here as a difference.
"""
from __future__ import annotations

import concurrent.futures
import difflib
import json
import os
import re
import subprocess
import sys
import tempfile
import threading
import uuid
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

REPO = Path(__file__).resolve().parents[2]
sys.path[:0] = [str(REPO / "tests"), str(REPO / "src")]

from fakes import FakeResponses, call, make_session, say, send_json, send_sse  # noqa: E402

COUNTERS = ("turn", "status", "finish_summary", "model_calls", "input_tokens", "cached_tokens", "cache_write_tokens",
            "output_tokens", "reasoning_tokens", "cost_usd", "last_context_tokens", "tool_calls", "bash_calls",
            "transcript_edits", "throttle_waits", "cost_known", "auth", "transcript_edit_pending")
# Runs the Python agent the way compare.main runs the Blood one.
PYTHON = """
import sys
from pathlib import Path
from freehand.runtime.agent import Agent
a = Agent(Path(sys.argv[2]))
if sys.argv[1] == "run":
    sys.exit(a.run())
a.start()
for message in sys.argv[3:]:
    print("%s: %s" % a.submit(message))
"""


class Script:
    """A service that answers each request with the next step: a function of (handler, request)."""

    def __init__(self, steps):
        self.requests, self.headers, self.paths = [], [], []
        outer = self

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *args):
                pass

            def do_POST(self):
                request = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
                outer.requests.append(request)
                outer.headers.append(dict(self.headers))
                outer.paths.append(self.path)
                steps[min(len(outer.requests), len(steps)) - 1](self, request)

        self.httpd = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.url = f"http://127.0.0.1:{self.httpd.server_address[1]}"
        threading.Thread(target=self.httpd.serve_forever, kwargs={"poll_interval": 0.02}, daemon=True).start()

    def close(self):
        self.httpd.shutdown()
        self.httpd.server_close()


def ok(*output, **extra):
    def step(handler, _request):
        send_json(handler, 200, {"id": "r", "status": "completed", "model": "fake", "output": list(output),
                                 "usage": {"input_tokens": 1234567, "output_tokens": 10}, **extra})
    return step


def error(status, code, message, headers=None):
    return lambda handler, _request: send_json(handler, status, {"error": {"code": code, "message": message}}, headers)


def stream(*events):
    return lambda handler, _request: send_sse(handler, list(events))


def edit(code):
    """A command by which the model edits its own transcript."""
    return "\n".join(["python3 - <<'PY'", "import json, os", "from pathlib import Path",
                      "p = Path(os.environ['FREEHAND_SESSION']) / 'transcript.json'", "t = json.loads(p.read_text())",
                      code, "p.write_text(json.dumps(t))", "PY"])


ORPHAN = "t['items'].append({'type': 'function_call_output', 'call_id': 'orphan', 'output': 'x'})"
IMAGE = ("t['items'].append({'type': 'message', 'role': 'user', 'content': [{'type': 'input_image', "
         "'image_url': 'data:image/png;base64,iVBORw0KGgo=', 'detail': 'auto'}]})")


def reject_orphan(handler, request):
    if any(i.get("call_id") == "orphan" for i in request["input"]):
        message = "No tool call found for function call output with call_id orphan."
        error(400, "validation_error", message)(handler, request)
    else:
        ok(say("recovered"))(handler, request)


def reject_image(handler, request):
    if '"type": "input_image"' in json.dumps(request["input"]):
        error(400, "invalid_value", "Invalid image data.")(handler, request)
    else:
        ok(say("no image"))(handler, request)


FAST = {"unbounded_connection_retries": False}
SCENARIOS = {
    "tool call, then reply": dict(fake=[[say("Creating it."), call("bash", 1, command="echo hello > hello.txt; ls")],
                                        [say("Done ✓")]]),
    "messages from a person": dict(messages=["Hi, naïve 🙂 test", "And \"again\"\n\tplease"], fake=[
        [call("bash", 1, command="echo one", description="Print one")], [say("first")], [say("second")]]),
    "command results": dict(fake=[
        [call("bash", 1, command="printf 'no newline'"), call("bash", 2, command="true"),
         call("bash", 3, command="echo out; echo err >&2; exit 3"), call("bash", 4, command="printf '\\xff\\xfe bad'"),
         call("bash", 5, command="printf 'a\\\\b \"$HOME\" %s\\n' '$x'  | sed \"s#$HOME#home#\""),
         call("bash", 6, command="echo \"$FREEHAND_SESSION\"; pwd | sed 's#.*/##'")], [say("ok")]]),
    "time limit": dict(fake=[[call("bash", 1, command="echo before; sleep 30 & sleep 30", timeout_s=1)], [say("ok")]]),
    "long output is cut": dict(config={"tool_output_max_chars": 101}, fake=[
        [call("bash", 1, command="for i in $(seq 1 90); do printf 'é%s,' $i; done")], [say("ok")]]),
    "bad calls": dict(fake=[
        [call("bash", 1), call("bash", 2, command="ls", timeout_s="soon"), call("bash", 3, command="ls", timeout_s=0),
         call("bash", 4, command=7), call("nope", 5, a="é"), call("bash", 6, command="echo t", timeout_s="5"),
         {**call("bash", 7), "arguments": "[1]"}], [say("ok")]]),
    "turn limit": dict(config={"max_turns": 2}, fake=[[call("bash", k, command=f"echo {k}")] for k in range(4)]),
    "cost limit": dict(config={"max_cost_usd": 0.004}, fake=[[call("bash", k, command=f"echo {k}")] for k in range(4)]),
    "settings": dict(config={"reasoning_effort": "low", "service_tier": "priority", "max_output_tokens": 500,
                             "reasoning_summary": "auto", "context_window": 400000, "model": "gw-gpt-6-astra",
                             "accounts": {"gw-": "team-a"}, "pricing_per_token": None, "parallel_tool_calls": False},
                     fake=[[call("bash", 1, command="true")], [say("ok")]]),
    "without streaming": dict(config={"stream": False, "status_line": False, "prompt_cache_key": False},
                              fake=[[call("bash", 1, command="true")], [say("ok")]]),
    "api key": dict(config={"api_key_env": "COMPARE_KEY"}, env={"COMPARE_KEY": " sk-test "}, fake=[[say("ok")]]),
    "another service gets no OpenAI key": dict(env={"OPENAI_API_KEY": "sk-secret"}, fake=[[say("ok")]]),
    "command environment": dict(config={"shell_environment_policy": {"ignore_default_excludes": False,
                                                                     "exclude": ["COMPARE_A*"], "set": {"NEW": "1"}}},
                                env={"COMPARE_KEY": "x", "COMPARE_A1": "x", "COMPARE_B": "kept"},
                                fake=[[call("bash", 1, command="env | grep -E '^(COMPARE|NEW)' | sort")], [say("ok")]]),
    "edited transcript": dict(steps=[ok(call("bash", 1, command=edit("t['items'] = t['items'][-1:]"))), ok(say("ok"))]),
    "rejected edit": dict(steps=[ok(call("bash", 1, command=edit(ORPHAN)), call("bash", 2, command="echo 2")),
                                 reject_orphan]),
    "broken edit": dict(steps=[ok(call("bash", 1, command="echo '{\"items\": 3}' > $FREEHAND_SESSION/transcript.json")),
                               ok(say("ok"))]),
    "rejected image": dict(steps=[ok(call("bash", 1, command=edit(IMAGE))), ok(call("bash", 2, command="true")),
                                  reject_image]),
    "background job": dict(fake=[
        [call("bash", 1, command="(sleep 1; echo late > late.txt) & echo started")],
        [call("bash", 2, command="sleep 2; cat late.txt")], [say("ok")]]),
    "resumed after the turn limit": dict(config={"max_turns": 1}, runs=2, fake=[
        [call("bash", 1, command="echo 1")], [call("bash", 2, command="echo 2")]]),
    "edited between runs": dict(config={"max_turns": 1}, runs=2, between=lambda items: items[:1], fake=[
        [call("bash", 1, command="echo 1")], [say("ok")]]),
    "stopped in the middle of a call": dict(config={"max_turns": 1}, runs=2, fake=[
        [call("bash", 1, command="echo 1"), call("bash", 2, command="echo 2")], [say("ok")]],
        between=lambda items: [i for i in items if i.get("call_id") != "call_bash_2" or i["type"] == "function_call"]),
    "a two-megabyte event": dict(fake=[[say("é" * 1_000_000)]]),
    "rejected reasoning": dict(steps=[
        ok({"type": "reasoning", "id": "rs", "summary": [], "encrypted_content": "e"}, call("bash", 1, command="true")),
        error(400, "invalid_value", "The encrypted content could not be verified."), ok(say("ok"))]),
    "service errors are retried": dict(steps=[error(500, "server_error", "oops"), error(503, "server_error", "busy"),
                                              ok(say("ok"))]),
    "rate limit": dict(steps=[error(429, "rate_limit_exceeded", "slow down", {"Retry-After": "0.1"}), ok(say("ok"))]),
    "failed streams": dict(steps=[
        stream({"type": "response.failed", "response": {"error": {"code": "server_error", "message": "x"}}}),
        stream({"type": "error", "code": "server_error", "message": "y"}),
        stream({"type": "response.created", "response": {}}), ok(say("ok"))]),
    "no quota": dict(rc=1, steps=[error(429, "insufficient_quota", "You exceeded your quota")]),
    "wrong key": dict(rc=1, config={"api_key_env": "COMPARE_KEY"}, env={"COMPARE_KEY": "sk"},
                      steps=[error(401, "invalid_api_key", "Incorrect API key provided")]),
    "unknown model": dict(rc=1, steps=[error(404, "model_not_found", "The model does not exist")]),
    "full context": dict(steps=[error(400, "context_length_exceeded", "Your input exceeds the context window")]),
    "gateway errors": dict(rc=1, steps=[lambda h, r: send_json(h, 403, {"message": 'APIError: {"error": {"message": '
                                                                                   '"Blocked   by policy"}} group'})]),
    "refusal": dict(steps=[ok({"type": "message", "role": "assistant", "id": "m",
                               "content": [{"type": "refusal", "refusal": "no"}]})]),
    "cut off reply": dict(steps=[
        ok(say("half"), status="incomplete", incomplete_details={"reason": "max_output_tokens"}), ok(say("rest"))]),
    "empty replies": dict(rc=1, steps=[ok()]),
    "nobody listens": dict(rc=1, dead=True),
}


def scrub(text, folder):
    """Text without what differs between two runs of the same thing: folders, times and ids."""
    once = json.dumps(str(folder))[1:-1]
    twice = json.dumps(once)[1:-1]      # the transcript is JSON inside JSON
    for form in (twice, once, str(folder), str(folder).replace("\\", "/")):
        text = text.replace(form, "<dir>")
    text = re.sub(r"[0-9.]+ min elapsed", "N min elapsed", text)
    text = re.sub(r"\[exit (-?[0-9]+), [0-9.]+s\]", r"[exit \1, Ns]", text)
    text = re.sub(r"after retrying for [0-9]+s", "after retrying for Ns", text)
    # The app has no command line, so it names no commands.
    text = text.replace(", or save a new one with `freehand login`.", ".")
    text = text.replace("another model with /model, or", "another model, or")
    return re.sub(r"127\.0\.0\.1:[0-9]+", "<host>", text)


def observe(which, binary, scenario):
    folder = Path(tempfile.mkdtemp(prefix="compare-"))
    api = FakeResponses(scenario["fake"]) if "fake" in scenario else Script(scenario.get("steps") or [ok()])
    if scenario.get("dead"):
        api.close()
    try:
        home = make_session(folder, api.url + "/v1", **{**FAST, **scenario.get("config", {})})
        messages = scenario.get("messages")
        command = [sys.executable, "-c", PYTHON] if which == "python" else [str(binary)]
        command += ["submit", str(home), *messages] if messages else ["run", str(home)]
        env = {k: v for k, v in os.environ.items() if k not in ("OPENAI_API_KEY", "FREEHAND_SESSION")}
        env.update(scenario.get("env", {}), FREEHAND_HOME=str(folder / "home"), PYTHONPATH=str(REPO / "src"),
                   PYTHONUTF8="1")
        for left in reversed(range(scenario.get("runs", 1))):
            run = subprocess.run(command, env=env, capture_output=True, text=True, encoding="utf-8", timeout=90)
            if left and "between" in scenario:
                path = home / "transcript.json"
                items = json.loads(path.read_text("utf-8"))["items"]
                path.write_text(json.dumps({"items": scenario["between"](items)}))
    finally:
        if not scenario.get("dead"):
            api.close()
    session = json.loads((home / ".state" / "meta.json").read_text("utf-8"))
    journal = [json.loads(line) for line in (home / "log" / "journal.jsonl").read_text("utf-8").splitlines()]
    seen = {
        "exit status": run.returncode,
        "answers": run.stdout,
        "requests": api.requests,
        "paths": api.paths,
        "headers": [{k.lower(): v for k, v in h.items()
                     if k.lower() in ("authorization", "content-type", "session_id")} for h in api.headers],
        "transcript": (home / "transcript.json").read_text("utf-8"),
        "counters": {k: session.get(k) for k in COUNTERS},
        "journal": [{k: v for k, v in j.items() if k in ("turn", "kind", "text", "tool", "args", "exit_code", "killed",
                                                         "chars", "status", "summary", "cost_usd", "items_after")}
                    for j in journal],
        "result": (home / "log" / "result.md").read_text("utf-8") if not messages else "",
        "files": {p.name: p.read_text("utf-8", "replace") for p in sorted((folder / "work").iterdir()) if p.is_file()},
    }
    seen["headers"] = [dict(sorted(h.items())) for h in seen["headers"]]
    text = json.dumps(seen, indent=1, ensure_ascii=False)
    for form in (session["session_id"], str(uuid.UUID(session["session_id"]))):
        text = text.replace(form, "<id>")
    return scrub(text, folder), run


def compare(name, binary):
    scenario = SCENARIOS[name]
    with concurrent.futures.ThreadPoolExecutor(2) as pool:
        (python, run), (blood, other) = pool.map(lambda w: observe(w, binary, scenario), ("python", "blood"))
    if run.returncode != scenario.get("rc", 0):
        return f"the Python agent ended with {run.returncode}:\n{run.stderr[-2000:]}"
    if python == blood:
        return None
    diff = difflib.unified_diff(python.splitlines(), blood.splitlines(), "python", "blood", n=1, lineterm="")
    return "\n".join(line[:600] for line in list(diff)[:40]) + ("\n" + other.stderr[-800:] if other.returncode else "")


def compare_prices(binary):
    from freehand.runtime import agent
    names = [*agent.PRICING, "gw-gpt-6-astra", "deepseek/deepseek-reasoner", "my-gateway-claude-opus-5-5",
             "claude-opus-5-5@eu", "x/kimi-k3:free", "unheard-of"]
    out = subprocess.run([str(binary), "prices", *names], capture_output=True, text=True, check=True).stdout
    for name, line in zip(names, out.splitlines(), strict=True):
        expected = agent.PRICING.get(agent.base_model(name))
        if expected and expected.get("long"):
            expected = {**expected, "long_above": expected.get("long_above", agent.LONG_CONTEXT_ABOVE)}
        if json.loads(line) != expected:
            return f"{name}: python {expected}, blood {line}"
    return None


def main():
    binary, names = Path(sys.argv[1]).resolve(), sys.argv[2:] or [*SCENARIOS, "prices"]
    failed = 0
    with concurrent.futures.ThreadPoolExecutor(max(1, (os.cpu_count() or 2) // 2)) as pool:
        for name, problem in zip(names, pool.map(
                lambda n: compare_prices(binary) if n == "prices" else compare(n, binary), names)):
            failed += problem is not None
            print(f"DIFFERENT  {name}\n{problem}\n" if problem else f"same       {name}", flush=True)
    print(f"{len(names) - failed} of {len(names)} the same")
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
