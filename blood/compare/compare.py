"""Runs the Python agent and the Blood agent on the same scripted sessions and compares what they did.

    pip install "anthropic>=1.13,<2" "microsoft-copilot-sdk==2.0.6" "google-auth[requests]>=2,<3"     # what Python uses
    blood build compare.main -o OUT && python compare/compare.py OUT [NAME...]

Each scenario starts one of upstream's fake services (tests/fakes.py, tests/fake_providers.py), gives both agents an
equal session folder, and compares every request, the transcript, the counters, the journal's events and the files the
commands wrote. Blood keeps every transcript as Responses items, so for other services only the requests are compared.
Upstream's own code and prompt are used as they are, so a merge that changes them shows up here as a difference.
"""
from __future__ import annotations

import base64
import concurrent.futures
import difflib
import json
import os
import random
import re
import subprocess
import sys
import tempfile
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
import uuid
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

REPO = Path(__file__).resolve().parents[2]
sys.path[:0] = [str(REPO / "tests"), str(REPO / "src"), str(Path(__file__).parent)]

import fake_copilot  # noqa: E402
from fake_providers import FakeAnthropic, FakeChat, text, thinking, tool_use  # noqa: E402
from fake_ws import FakeResponsesWS  # noqa: E402
from fakes import FakeAuth, FakeResponses, call, make_session, say, send_json, send_sse, signed_in_store  # noqa: E402

COUNTERS = ("turn", "status", "finish_summary", "model_calls", "input_tokens", "cached_tokens", "cache_write_tokens",
            "output_tokens", "reasoning_tokens", "cost_usd", "last_context_tokens", "tool_calls", "bash_calls",
            "transcript_edits", "throttle_waits", "cost_known", "auth", "transcript_edit_pending", "cache_keepalives",
            "cache_keepalive_cost_usd")
# Runs the Python agent the way compare.main runs the Blood one.
PYTHON = """
import sys
from pathlib import Path
from freehand.runtime.agent import Agent
a = Agent(Path(sys.argv[2]))
if sys.argv[1] == "run":
    sys.exit(a.run())
a.start()
if sys.argv[1] == "steer":
    import json, threading, time
    a.steerable = True
    def look():
        while True:
            for f in sorted(Path(sys.argv[2], ".state/inbox").glob("*.json")):
                text = json.loads(f.read_text("utf-8"))["text"]
                f.unlink()
                a.queue_message(text)
            time.sleep(0.05)
    threading.Thread(target=look, daemon=True).start()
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


CHAT = {"provider": "openai-chat"}
CLAUDE = {"provider": "anthropic", "model": "claude-opus-5-5", "api_key_env": "COMPARE_KEY"}
WARM = {**CLAUDE, "cache_keepalive_s": 0.3}
PLAN = {"auth": "chatgpt", "max_output_tokens": 500, "stream": False}
KEY = {"COMPARE_KEY": "sk-test"}
VERTEX = "/v1/projects/my-project/locations/global"


COPILOT = {"provider": "copilot", "auth": "auto", "api_key_env": None, "model": "gpt-6-astra",
           "api_base": "https://api.githubcopilot.com"}
USED = {"inputTokens": 1000, "outputTokens": 30, "cacheReadTokens": 800, "cacheWriteTokens": 5, "finishReason": "stop"}
IDLE = ("session.idle", {})
COUNTED = fake_copilot.PLAN["session.metadata.getContextAttribution"]["contextAttribution"]
# Makes the Python agent start the scripted program instead of loading GitHub's as a library.
START_FAKE = """
import os, sys
if "freehand.copilot_bridge" in sys.orig_argv:
    import copilot
    copilot.RuntimeConnection.for_inprocess = staticmethod(lambda base_directory: (
        copilot.RuntimeConnection.for_spawned_stdio(path=os.environ["BLOODYHANDS_COPILOT"], base_directory=base_directory)))
"""


def copilot_turn(said, *calls, usage=()):
    """What GitHub's program says during one step: the text in two pieces, the counts, the message and its limit."""
    half = len(said) // 2
    asked = [{"toolCallId": f"call_{said[:3]}{i}", "name": name, "arguments": args, "type": "function"}
             for i, (name, args) in enumerate(calls)]
    return [("assistant.turn_start", {}),
            *(("assistant.message_delta", {"deltaContent": d}) for d in (said[:half], said[half:]) if d),
            ("assistant.usage", {**USED, **dict(usage)}),
            ("assistant.message", {"content": said, "toolRequests": asked}),
            *([("session.error", {"errorType": "max_tool_turns"})] if calls else []), IDLE]


def chunks(*parts, end="[DONE]"):
    """Chat Completions chunks, each given as the delta of its only choice, or whole."""
    whole = [p if "choices" in p or "error" in p else {"choices": [{"index": 0, "delta": p}]} for p in parts]
    raw = "".join(f"data: {json.dumps(p)}\n\n" for p in whole) + (f"data: {end}\n\n" if end else "")

    def step(handler, _request):
        handler.send_response(200)
        handler.send_header("Content-Type", "text/event-stream")
        handler.end_headers()
        handler.wfile.write(raw.encode())
    return step


def piece(name=None, arguments="", **fields):
    return {"tool_calls": [{**fields, "function": {**({"name": name} if name else {}), "arguments": arguments}}]}


def finish(reason="stop"):
    return {"choices": [{"index": 0, "delta": {}, "finish_reason": reason}],
            "usage": {"prompt_tokens": 10, "completion_tokens": 2}}


LS, PWD = json.dumps({"command": "echo ls"}), json.dumps({"command": "echo pwd"})
RUN = {"tool_calls": [("bash", {"command": "echo hi", "description": "Say hi"})]}


def refuse_stream_options(handler, request):
    if "stream_options" in request:
        error(400, "invalid", "Unknown field: stream_options")(handler, request)
    else:
        chunks({"content": f"reply {len(request['messages'])}"}, finish())(handler, request)


def small(**settings):
    """Settings under which a short conversation is already long enough to be summarized."""
    return {"compaction": {"enabled": True, "threshold_tokens": 2000, "keep_recent_tokens": 20, **settings}}


def summarized(summary=ok(say("the summary")), after=ok(say("ok"))):
    """A long command and a short one, then `after` once the long one is summarized; `summary` answers for that."""
    def step(handler, request):
        sent = json.dumps(request["input"])
        if not request["tools"]:
            answer = summary if "Result]: xxxx" in sent or "xxxxxxxxxx" in sent else ok()
        elif "<summary>" in sent:
            answer = after
        elif "echo 2" in sent:
            answer = ok(say("not summarized"))
        else:
            number, command = (2, "echo 2") if "xxxxxxxxxx" in sent else (1, LONG)
            answer = ok(call("bash", number, command=command))
        answer(handler, request)
    return [step]


def too_long(handler, request):
    """Refuses whatever still holds the long output, as a service with a small window would."""
    sent = json.dumps(request["input"])
    if "echo 2" in sent and request["tools"] and "<summary>" not in sent:
        return error(400, "context_length_exceeded", "Your input exceeds the context window")(handler, request)
    return summarized()[0](handler, request)


LONG = "printf 'x%.0s' $(seq 1 9000)"
FAST = {"unbounded_connection_retries": False}
SCENARIOS = {
    "tool call, then reply": dict(fake=[[say("Creating it."), call("bash", 1, command="echo hello > hello.txt; ls")],
                                        [say("Done ✓")]]),
    "messages from a person": dict(messages=["Hi, naïve 🙂 test", "And \"again\"\n\tplease"], fake=[
        [call("bash", 1, command="echo one", description="Print one")], [say("first")], [say("second")]]),
    "progress updates": dict(config={"progress_updates": True}, fake=[
        *[[call("bash", k, command=f"echo {k}")] for k in range(12)], [say("Half way."), call("bash", 20, command="ls")],
        *[[call("bash", k, command=f"echo {k}")] for k in range(30, 48)], [say("ok")]]),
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
    "a summary at the limit": dict(config=small(), steps=summarized()),
    "a summary of a summary": dict(config=small(), messages=["a" * 9000, "second", "third", "fourth"], fake=[
        [say("y" * 9000)], [say("two")], [say("one")], [say("z" * 9000)], [say("two")], [say("ok")]]),
    "a summary that comes back empty": dict(config=small(), steps=summarized(summary=ok())),
    "a summary with a call": dict(config=small(), steps=summarized(
        summary=ok(say("x"), call("bash", 9, command="ls")))),
    "a summary that cannot be made": dict(config={**small(), "request_max_retries": 0, "stream_max_retries": 0},
                                          steps=summarized(summary=error(500, "server_error", "oops"))),
    "a summary near the window": dict(config={"context_window": 19000, "compaction": {"keep_recent_tokens": 20}},
                                      steps=summarized()),
    "a summary with a budget per model": dict(config=small(threshold_tokens=None, reserve_tokens=0, model_overrides={
        "openai-responses/fake": {"threshold_tokens": 2000}}), steps=summarized()),
    "a summary when the context is full": dict(config={"compaction": {"keep_recent_tokens": 10}}, steps=[too_long]),
    "a summary the service refuses": dict(rc=1, config=small(), steps=summarized(
        after=error(400, "invalid_value", "Invalid 'input[1]'"))),
    "a summary that costs too much": dict(config={**small(), "max_cost_usd": 45}, steps=summarized()),
    "gateway errors": dict(rc=1, steps=[lambda h, r: send_json(h, 403, {"message": 'APIError: {"error": {"message": '
                                                                                   '"Blocked   by policy"}} group'})]),
    "refusal": dict(steps=[ok({"type": "message", "role": "assistant", "id": "m",
                               "content": [{"type": "refusal", "refusal": "no"}]})]),
    "cut off reply": dict(steps=[
        ok(say("half"), status="incomplete", incomplete_details={"reason": "max_output_tokens"}), ok(say("rest"))]),
    "empty replies": dict(rc=1, steps=[ok()]),
    "nobody listens": dict(rc=1, dead=True),
    "chat: tool calls and messages": dict(config=CHAT, messages=["Hi 🙂", "again"], chat=[
        {"content": "Let me look.", **RUN}, {"tool_calls": [*RUN["tool_calls"], ("bash", {"command": "echo two"})]},
        {"content": "done"}, {"content": "second"}]),
    "chat: reasoning goes back to DeepSeek": dict(config={**CHAT, "model": "deepseek-v4-pro"}, chat=[
        {"reasoning": "hm", **RUN}, RUN, {"content": "done", "reasoning": "ok"}]),
    "chat: reasoning stays here for others": dict(config=CHAT, chat=[{"reasoning": "hm", **RUN}, {"content": "ok"}]),
    "chat: signed thoughts": dict(config=CHAT, chat=[
        {"reasoning_details": [{"type": "reasoning.text", "text": "a", "signature": "s"}], "tool_calls": [
            ("bash", {"command": "true"}, {"extra_content": {"google": {"thought_signature": "sig"}}})]},
        {"content": "ok"}]),
    "chat: Mistral's ids": dict(config={**CHAT, "model": "mistral-large-4"}, messages=["a", "b"], chat=[
        {"tool_calls": [("bash", {"command": "true"}), ("bash", {"command": "true"})]}, {"content": "ok"}]),
    "chat: whole replies": dict(config={**CHAT, "stream": False}, chat=[
        ("json", RUN), ("json", {"content": "ok"})]),
    "chat: a key and settings": dict(env=KEY, config={**CHAT, "api_key_env": "COMPARE_KEY", "max_output_tokens": 9,
                                                      "model": "gpt-6-astra", "request_extra": {"top_p": 0.5}},
                                     chat=[{"content": "ok"}]),
    "chat: another service gets no OpenAI key": dict(config=CHAT, env={"OPENAI_API_KEY": "sk-secret"},
                                                     chat=[{"content": "ok"}]),
    "chat: errors": dict(rc=1, config=CHAT, chat=[("error", 401, {"error": {"message": "No key"}})]),
    "chat: full context": dict(config=CHAT, chat=[("error", 400, {"error": {"message": "maximum context length"}})]),
    "chat: no count of tokens": dict(config=CHAT, messages=["a", "b"], steps=[refuse_stream_options]),
    "chat: calls without numbers or ids": dict(config=CHAT, steps=[
        chunks(piece("bash", LS), piece("bash", PWD), finish("tool_calls")),
        chunks(piece("bash", LS[:4], index=0, id="a"), piece(None, LS[4:], index=0),
               piece("bash", PWD, index=0, id="b"), finish("tool_calls"), end=None),
        chunks(piece("bash", LS, index="1", id="x"), piece("bash", PWD, index=0, id="y"), finish("tool_calls")),
        chunks({"content": "ok"}, finish())]),
    "chat: failed streams": dict(config=CHAT, steps=[
        chunks({"content": "cut"}, end=None), chunks({"error": {"message": "busy", "code": 502}}),
        chunks({"error": "plain words"}),
        chunks(piece("bash", LS[:4], index=0, id="a"), piece("bash", LS[:4], index=1, id="b"), piece(None, LS[4:])),
        chunks({"content": "ok"}, finish())]),
    "chat: a reply at its limit": dict(config=CHAT, steps=[
        chunks({"content": "half"}, finish("length")), chunks({"content": "rest"}, finish())]),
    "chat: a summary": dict(config={**CHAT, **small(threshold_tokens=500)}, chat=[
        {"tool_calls": [("bash", {"command": LONG})]}, {"content": "no use"}, RUN, {"content": "short"},
        {"content": "ok"}]),
    "chat: refusal": dict(config=CHAT, steps=[chunks({"content": "x"}, finish("content_filter"))]),
    "chat: empty replies": dict(rc=1, config=CHAT, steps=[chunks(finish())]),
    "chat: a person's own key at a router": dict(config={**CHAT, "model": "x", "pricing_per_token": None}, steps=[
        chunks({"content": "ok"}, {**finish(), "usage": {"prompt_tokens": 9, "completion_tokens": 1, "cost": 0.01,
               "is_byok": True, "cost_details": {"upstream_inference_cost": 0.2}}})]),
    "chatgpt: a turn": dict(config=PLAN, signin={}, fake=[[call("bash", 1, command="true")], [say("ok")]]),
    "chatgpt: a token near its end": dict(config=PLAN, signin={"expires_in": 60}, fake=[
        [call("bash", 1, command="true")], [say("ok")]]),
    "chatgpt: a refused token": dict(config=PLAN, signin={}, steps=[
        error(401, "token_expired", "expired"), ok(say("ok"))]),
    "chatgpt: a token refused twice": dict(rc=1, config=PLAN, signin={}, steps=[error(401, "token_expired", "no")]),
    "chatgpt: a sign-in that ended": dict(rc=1, config=PLAN, signin={"expires_in": 60, "error": "invalid_grant"},
                                          fake=[[say("ok")]]),
    "chatgpt: a sign-in service that fails": dict(rc=1, config={**PLAN, "stream_max_retries": 1}, fake=[[say("ok")]],
                                                  signin={"expires_in": 60, "error": "server_error"}),
    "chatgpt: nobody signed in": dict(rc=1, config=PLAN, fake=[[say("ok")]]),
    "chatgpt: used up": dict(rc=1, config=PLAN, signin={}, steps=[stream({"type": "response.failed", "response": {
        "error": {"code": "subscription_sharing_usage_limit_exceeded", "message": "used up"}}})]),
    "chatgpt: another address gets no token": dict(signin={}, fake=[[say("ok")]]),
    "copilot: tool calls and messages": dict(config=COPILOT, messages=["Hi 🙂", "again"], copilot={"turns": [
        copilot_turn("Let me look.", ("bash", {"command": "echo é"}), ("bash", {"command": "echo two"})),
        copilot_turn("", ("bash", {"command": "true"}), usage={"inputTokens": 900, "cacheReadTokens": 800}),
        copilot_turn("done"), copilot_turn("second")]}),
    "copilot: a model that takes no effort": dict(config={**COPILOT, "model": "plain"}, copilot={"turns": [
        copilot_turn("ok")]}),
    "copilot: a reply in parts": dict(config=COPILOT, copilot={"turns": [[
        ("assistant.turn_start", {}), ("assistant.reasoning_delta", {"deltaContent": "hm"}),
        ("session.usage_info", {"tokenLimit": 90000}), ("assistant.usage", USED),
        ("assistant.message", {"content": "one ", "chunkIndex": 0, "chunkCount": 2}),
        ("assistant.message", {"content": "two", "chunkIndex": 1, "chunkCount": 2}), IDLE]]}),
    "copilot: a reply at its limit": dict(config=COPILOT, copilot={"turns": [
        copilot_turn("half", usage={"finishReason": "length"}), copilot_turn("rest")]}),
    "copilot: refusal": dict(config=COPILOT, copilot={"turns": [
        copilot_turn("x", usage={"finishReason": "content_filter"})]}),
    "copilot: no reply": dict(rc=1, config=COPILOT, copilot={"turns": [[("assistant.turn_start", {}), IDLE]]}),
    "copilot: errors": dict(config=COPILOT, copilot={"turns": [
        [("session.error", {"errorType": "x", "message": "token ghp_1", "statusCode": 503})], copilot_turn("ok")]}),
    "copilot: too many requests": dict(rc=1, config=COPILOT, copilot={"turns": [
        [("session.error", {"errorType": "x", "message": "slow down", "statusCode": 429})]]}),
    "copilot: a method that fails": dict(rc=1, config=COPILOT, copilot={"answers": {
        "session.history.importConversation": {"error": "secret details"}}}),
    "copilot: no count of the context": dict(config=COPILOT, copilot={"turns": [copilot_turn("ok")], "answers": {
        "session.metadata.getContextAttribution": {"error": "Unhandled method"}}}),
    "copilot: nobody signed in": dict(rc=1, config=COPILOT, copilot={"answers": {
        "auth.getStatus": {"isAuthenticated": False}}}),
    "copilot: managed settings": dict(rc=1, config=COPILOT, copilot={"answers": {
        "session.managedSettings.get": {**fake_copilot.POLICY, "managedKeys": ["x"]}}}),
    "copilot: settings that become managed": dict(rc=1, config=COPILOT, copilot={
        "turns": [copilot_turn("no", ("bash", {"command": "echo no > ran.txt"}))],
        "answers": {"session.managedSettings.get": [fake_copilot.POLICY, {**fake_copilot.POLICY, "failClosed": True}]}}),
    "copilot: full context": dict(config=COPILOT, copilot={"answers": {"session.metadata.getContextAttribution": {
        "contextAttribution": {**COUNTED, "totalTokens": 130001}}}}),
    "copilot: a summary of its own": dict(config=COPILOT, copilot={"turns": [[
        ("assistant.turn_start", {}), ("session.compaction_start", {"currentTokens": 125000, "tokenLimit": 120000}),
        ("session.error", {"errorType": "x"})]]}),
    "copilot: a summary in the background": dict(config=COPILOT, copilot={"turns": [[
        ("session.compaction_start", {"execution": "background"}), *copilot_turn("ok")]]}),
    "copilot: a summary at the limit": dict(config={**COPILOT, **small(threshold_tokens=500)}, copilot={"turns": [
        copilot_turn("one", ("bash", {"command": LONG})), copilot_turn("two", ("bash", {"command": "echo 2"})),
        copilot_turn("short"), copilot_turn("ok"), copilot_turn("ok")]}),
    "copilot: settings it cannot take": dict(rc=1, config={**COPILOT, "max_output_tokens": 100}, copilot={}),
    "claude: tool calls and messages": dict(env=KEY, config=CLAUDE, messages=["Hi 🙂", "again"], claude=[
        [thinking("hm", "sig1"), text("Let me look."), tool_use("bash", 1, command="echo é"),
         tool_use("bash", 2, command="echo two")],
        [thinking("", "sig2"), tool_use("bash", 3, command="true")], [text("done")], [text("second")]]),
    "claude: an older model": dict(env=KEY, config={**CLAUDE, "model": "claude-haiku-4-5"}, claude=[
        [tool_use("bash", k, command="true")] for k in range(3)] + [[text("ok")]]),
    "claude: settings": dict(env=KEY, config={**CLAUDE, "reasoning_effort": "none", "max_output_tokens": 5000,
                                              "parallel_tool_calls": False, "status_line": False}, claude=[
        [tool_use("bash", 1, command="true")], [text("ok")]]),
    "claude: shown thinking": dict(env=KEY, config={**CLAUDE, "reasoning_summary": "auto"}, claude=[[text("ok")]]),
    "claude: no key": dict(rc=1, config={**CLAUDE, "api_key_env": None}, claude=[[text("ok")]]),
    "claude: a summary": dict(env=KEY, config={**CLAUDE, **small(threshold_tokens=500)}, claude=[
        [thinking("a", "b"), tool_use("bash", 1, command=LONG)], [text("no use")],
        [thinking("c", "d"), tool_use("bash", 2, command="true")],
        [text("short")], [text("ok")]]),
    "claude: refusal": dict(env=KEY, config=CLAUDE, claude=[([text("x")], "refusal", {"category": "cyber"})]),
    "claude: a reply at its limit": dict(env=KEY, config=CLAUDE, claude=[
        ([text("half"), tool_use("bash", 1, command="echo no > ran.txt")], "max_tokens"), [text("rest")]]),
    "claude: full context": dict(env=KEY, config=CLAUDE, claude=[
        ([text("x")], "model_context_window_exceeded")]),
    "claude: a cut stream": dict(env=KEY, config=CLAUDE, claude=[("cut", [thinking("a", "b")]), [text("ok")]]),
    "claude: errors": dict(rc=1, env=KEY, config=CLAUDE, claude=[
        ("error", 529, {"type": "error", "error": {"type": "overloaded_error", "message": "Overloaded"}}),
        ("error", 400, {"type": "error", "error": {"type": "invalid_request_error", "message": "credit too low"}})]),
    "claude: rejected thinking": dict(env=KEY, config=CLAUDE, claude=[
        [thinking("a", "b"), tool_use("bash", 1, command="true")],
        ("error", 400, {"error": {"type": "invalid_request_error", "message": "Invalid signature in thinking"}}),
        [text("ok")]]),
    "a price from the catalog": dict(config={"model": "gw/new-model"}, catalog={"gw/new-model": {"pricing": {
        "input": 1e-3, "cached_input": 1e-4, "cache_write": 2e-3, "output": 5e-3,
        "long": {"input": 1, "cached_input": 1, "cache_write": 1, "output": 1}, "long_above": 10**6}}},
        fake=[[say("ok")]]),
    "steer: into a reply": dict(steer="stop, naïve 🙂", ws=[
        {"output": [say("Half a poem.")], "hold": True, "continue": [say("Steered.")]}, [say("And on.")]],
        messages=["write a poem", "go on"]),
    "steer: into a command": dict(steer="also note this", messages=["run it"], ws=[
        {"output": [call("bash", 1, command="echo hi")], "hold": True, "continue": None}, [say("Done, and noted.")]]),
    "steer: then a command": dict(steer="list it", messages=["say hi"], ws=[
        {"output": [say("Hi.")], "hold": True, "continue": [call("bash", 1, command="echo listed")]}, [say("There.")]]),
    "steer: no websockets": dict(refuse=404, messages=["hi", "again"], ws=[[say("Over HTTP.")], [say("Still HTTP.")]]),
    "steer: a refused key": dict(refuse=401, messages=["hi"], ws=[[say("never")]]),
    "steer: a failing service": dict(refuse=503, messages=["hi"], ws=[[say("never")]]),
    "vertex: chat": dict(google=True, at=VERTEX + "/endpoints/openapi", messages=["Hi", "again"], config={
        **CHAT, "auth": "google", "model": "google/gemini-4-neon"}, chat=[
        {"tool_calls": [("bash", {"command": "echo hi"})]}, {"content": "one"}, {"content": "two"}]),
    "vertex: claude": dict(google=True, at=VERTEX, config={**CLAUDE, "auth": "google"}, claude=[
        [thinking("hm", "sig"), tool_use("bash", 1, command="echo hi")], [text("ok")]]),
    "vertex: a refused token is renewed once": dict(google=True, at=VERTEX, config={**CLAUDE, "auth": "google"}, claude=[
        ("error", 401, {"error": {"message": "expired"}}), [text("ok")]]),
    "vertex: claude keeps the cache": dict(google=True, at=VERTEX, config={
        **WARM, "auth": "google", "cache_keepalive_max": 2}, claude=[
        [tool_use("bash", 1, command="sleep 2")], [text("ok")]]),
    "claude: a long command keeps the cache": dict(env=KEY, config={**WARM, "cache_keepalive_max": 2}, claude=[
        [tool_use("bash", 1, command="sleep 2; echo ready")], [text("ok")]]),
    "claude: a refresh that would not pay": dict(env=KEY, config={**WARM, "pricing_per_token": {
        "input": 1e-5, "cached_input": 1e-6, "cache_write": 3e-6, "output": 5e-5}}, claude=[
        [tool_use("bash", 1, command="sleep 2")], [text("ok")]]),
    "claude: a refresh over the budget": dict(env=KEY, config={**WARM, "max_cost_usd": 0.0019}, claude=[
        [tool_use("bash", 1, command="sleep 1.5")], [text("ok")]]),
    "claude: a refresh that writes": dict(env=KEY, config=WARM, service={"keepalive_usage": {
        "input_tokens": 0, "cache_creation_input_tokens": 490, "cache_read_input_tokens": 510}}, claude=[
        [tool_use("bash", 1, command="sleep 1.5")], [text("ok")]]),
    "claude: refused refreshes": dict(env=KEY, config=WARM, service={"refuse_empty": True}, claude=[
        [tool_use("bash", 1, command="sleep 1")], [tool_use("bash", 2, command="sleep 1")], [text("ok")]]),
    "claude: a failing refresh": dict(env=KEY, config=WARM, service={"keepalive_error": (529, {})}, claude=[
        [tool_use("bash", 1, command="sleep 1.5; echo fine")], [text("ok")]]),
    "claude: a killed command and its cache": dict(env=KEY, config={**WARM, "cache_keepalive_max": 1}, claude=[
        [tool_use("bash", 1, command="sleep 30", timeout_s=1)], [text("ok")]]),
    # The command ends on time, whatever the service does.
    "claude: a refresh without an answer": dict(env=KEY, config=WARM, seconds=8, service={
        "answer_keepalive": lambda *_: time.sleep(15)}, claude=[
        [tool_use("bash", 1, command="sleep 1; echo on time")], [text("ok")]]),
    "claude: no refreshes": dict(env=KEY, config={**WARM, "cache_keepalive_s": 0}, claude=[
        [tool_use("bash", 1, command="sleep 1")], [text("ok")]]),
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
    # The transcript is in one form for every service, so the prompt always names that form's images.
    text = text.replace("an image_url part", "an input_image part").replace("an image block", "an input_image part")
    text = text.replace("not signed in with ChatGPT; run `freehand login`",
                        "Not signed in with ChatGPT. Sign in in Settings.")
    text = re.sub(r"the ChatGPT sign-in is no longer valid (\(\w+\)); run `freehand login`",
                  r"The ChatGPT sign-in is no longer valid \1. Sign in again in Settings.", text)
    text = text.replace("Run `freehand login` to sign in again.", "Sign in again in Settings.")
    text = text.replace("Run `freehand login copilot` to sign in again.", "Sign in again in Settings.")
    text = text.replace("Freehand's external tool loop", "BloodyHands' external tool loop")
    # Python talks to GitHub's program through GitHub's SDK, and explains how to install that.
    text = text.replace("The Copilot SDK could not complete this operation. Check its runtime installation, sign-in, model "
                        "access and network; see docs/copilot.md.", "GitHub Copilot could not complete this operation. "
                        "Check the sign-in, the model access and the network.")
    text = text.replace("Freehand's share", "BloodyHands' share")
    # The app has no command line, so it names no commands.
    text = text.replace(", or save a new one with `freehand login`.", ".")
    text = text.replace('with --api-key-env (or \\"api_key_env\\" in config.json)', 'in \\"api_key_env\\" in config.json')
    text = text.replace("another model with /model, or", "another model, or")
    return re.sub(r"127\.0\.0\.1:[0-9]+", "<host>", text)


def copilot_env(folder, plan):
    """What makes both agents start the scripted program in place of GitHub's."""
    (folder / "patch").mkdir()
    (folder / "patch" / "sitecustomize.py").write_text(START_FAKE)
    (folder / "copilot.json").write_text(json.dumps({**plan, "log": str(folder / "copilot.log")}))
    return {"FAKE_COPILOT": str(folder / "copilot.json"),
            "BLOODYHANDS_COPILOT": str(fake_copilot.program(folder / "program")),
            "PYTHONPATH": os.pathsep.join(map(str, (REPO / "src", Path(__file__).parent.resolve(), folder / "patch")))}


def copilot_requests(folder):
    log = folder / "copilot.log"
    out = []
    for method, params in map(json.loads, log.read_text("utf-8").splitlines() if log.exists() else []):
        if method != "runtime.shutdown":        # the SDK says goodbye to the program; ours just ends
            out.append([method, {**params, **({"sessionId": "<session>"} if "sessionId" in params else {})}])
    return out


class FakeGoogle:
    """Google's sign-in service for a service account made for this run. It keeps what each signed claim says."""

    def __init__(self, home):
        from cryptography.hazmat.primitives import hashes, serialization
        from cryptography.hazmat.primitives.asymmetric import padding, rsa
        key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
        outer, self.claims = self, []

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *args):
                pass

            def do_POST(self):
                form = urllib.parse.parse_qs(self.rfile.read(int(self.headers["Content-Length"])).decode())
                said, signature = form["assertion"][0].rsplit(".", 1)
                head, claim, signed = (base64.urlsafe_b64decode(x + "=" * (-len(x) % 4)) for x in (
                    *said.split("."), signature))
                key.public_key().verify(signed, said.encode(), padding.PKCS1v15(), hashes.SHA256())
                claim = json.loads(claim)
                claim["lasts"] = claim.pop("exp") - claim.pop("iat")
                outer.claims.append([form["grant_type"], json.loads(head), claim])
                send_json(self, 200, {"access_token": f"google-{len(outer.claims)}", "expires_in": 3600,
                                      "token_type": "Bearer"})

        self.httpd = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        threading.Thread(target=self.httpd.serve_forever, kwargs={"poll_interval": 0.02}, daemon=True).start()
        home.mkdir(exist_ok=True)
        self.file = home / "account.json"
        self.file.write_text(json.dumps({
            "type": "service_account", "project_id": "my-project", "private_key_id": "k1",
            "client_email": "agent@my-project.example", "client_id": "1",
            "token_uri": f"http://127.0.0.1:{self.httpd.server_address[1]}/token",
            "private_key": key.private_bytes(serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8,
                                             serialization.NoEncryption()).decode()}))

    def close(self):
        self.httpd.shutdown()
        self.httpd.server_close()


def observe(which, binary, scenario):
    folder = Path(tempfile.mkdtemp(prefix="compare-"))
    fakes = {"fake": FakeResponses, "chat": FakeChat, "claude": FakeAnthropic}
    kind = next((k for k in fakes if k in scenario), "")
    api = FakeResponsesWS(json.loads(json.dumps(scenario["ws"])), scenario.get("refuse")) if "ws" in scenario else \
        fakes[kind](scenario[kind]) if kind else Script(scenario.get("steps") or [ok()])
    if "ws" in scenario:
        api.httpd.handle_error = lambda *_: None        # a socket that the other side has closed
    if scenario.get("refuse") in (401, 503):            # such a service refuses HTTP as well
        handler = api.httpd.RequestHandlerClass
        handler.do_POST = lambda self: (self.rfile.read(int(self.headers["Content-Length"])), self.do_GET())
    for name, value in scenario.get("service", {}).items():
        setattr(api, name, value)
    provider = scenario.get("config", {}).get("provider")
    auth = FakeAuth()
    google = FakeGoogle(folder / "google") if scenario.get("google") else None
    if scenario.get("dead"):
        api.close()
    try:
        if "ws" in scenario:
            scenario = {**scenario, "config": {"mid_turn_steering": True}}
        home = make_session(folder, api.url + scenario.get("at", "" if provider == "anthropic" else "/v1"), **{**FAST, **scenario.get("config", {})})
        if "signin" in scenario:
            sign = scenario["signin"]
            auth.refresh_error = sign.get("error")
            signed_in_store(folder / "home", expires_in=sign.get("expires_in", 3600))
        if "catalog" in scenario:
            (folder / "home").mkdir(exist_ok=True)
            (folder / "home/models.json").write_text(json.dumps({"models": scenario["catalog"]}), "utf-8")
        messages = scenario.get("messages")
        command = [sys.executable, "-c", PYTHON] if which == "python" else [str(binary)]
        command += ["steer" if "ws" in scenario else "submit", str(home), *messages] if messages else ["run", str(home)]
        env = {k: v for k, v in os.environ.items() if k not in ("OPENAI_API_KEY", "FREEHAND_SESSION")}
        env.update(scenario.get("env", {}), FREEHAND_HOME=str(folder / "home"), FREEHAND_AUTH_BASE=auth.url, PYTHONPATH=str(REPO / "src"),
                   PYTHONUTF8="1")
        if google:
            env["GOOGLE_APPLICATION_CREDENTIALS"] = str(google.file)
        if "copilot" in scenario:
            env.update(copilot_env(folder, scenario["copilot"]))
        if "steer" in scenario:
            def leave():
                if api.holding.wait(20):
                    inbox = home / ".state" / "inbox"
                    inbox.mkdir(parents=True)
                    said = {"after": False, "text": scenario["steer"], "pictures": []}
                    (inbox / "1.new").write_text(json.dumps(said), "utf-8")
                    (inbox / "1.new").rename(inbox / "00000000000000000001.json")
            threading.Thread(target=leave, daemon=True).start()
        for left in reversed(range(scenario.get("runs", 1))):
            began = time.monotonic()
            run = subprocess.run(command, env=env, capture_output=True, text=True, encoding="utf-8", timeout=90)
            if time.monotonic() - began > scenario.get("seconds", 90):
                run.returncode = "too late"
            if left and "between" in scenario:
                path = home / "transcript.json"
                items = json.loads(path.read_text("utf-8"))["items"]
                path.write_text(json.dumps({"items": scenario["between"](items)}))
    finally:
        auth.close()
        if google:
            google.close()
        if not scenario.get("dead"):
            api.close()
    if "ws" in scenario:
        api.requests, api.paths, api.headers = [api.creates, api.steers, api.http], [], []
    session = json.loads((home / ".state" / "meta.json").read_text("utf-8"))
    asked = copilot_requests(folder)
    journal = [json.loads(line) for line in (home / "log" / "journal.jsonl").read_text("utf-8").splitlines()]
    seen = {
        "exit status": run.returncode,
        "answers": run.stdout,
        # The official SDK that Python uses for Claude has its own order of fields.
        "requests": json.loads(json.dumps(asked or api.requests, sort_keys=provider in ("anthropic", "copilot"))),
        "refreshes": json.loads(json.dumps(getattr(api, "keepalives", []), sort_keys=True)),
        "paths": api.paths,
        "headers": [{k.lower(): v for k, v in h.items()
                     if k.lower() in ("authorization", "content-type", "session_id", "x-api-key",
                                                          "anthropic-version", "anthropic-beta")} for h in api.headers],
        "transcript": "" if provider else (home / "transcript.json").read_text("utf-8"),
        "counters": {k: session.get(k) for k in COUNTERS},
        "journal": [{k: v for k, v in j.items() if k in ("turn", "kind", "text", "tool", "args", "exit_code", "killed",
                                                         "chars", "status", "summary", "cost_usd", "items_after",
                                                         "error", "reason", "purpose", "ok", "hit", "new_items", "fallback", "when", "steered") or (not provider and k in (
                                                         "tokens_before", "tokens_after_est", "images_before",
                                                         "images_after", "estimated_tokens_after", "old_items"))}
                    for j in journal],
        "result": (home / "log" / "result.md").read_text("utf-8") if not messages else "",
        "files": {p.name: p.read_text("utf-8", "replace") for p in sorted((folder / "work").iterdir()) if p.is_file()},
    }
    if google:
        seen["google"] = json.loads(json.dumps(google.claims, sort_keys=True))
    store = folder / "home" / "auth.json"
    if store.exists():
        accounts = json.loads(store.read_text("utf-8"))["accounts"]
        seen["sign-in"] = [auth.forms, {who: {k: v for k, v in sorted(a.items()) if k in (
            "access_token", "refresh_token", "client_id", "scopes", "plan_usage")} for who, a in accounts.items()}]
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
    # What the synced catalog says, for names that a gateway puts words before.
    home = Path(tempfile.mkdtemp(prefix="compare-"))
    models = {n: {"pricing": {"input": i}} for i, n in enumerate(
        ("next-astra", "gpt-next-astra", "gw-gpt-next-astra", "Exact/Name:x", "qwenext-1", "é-new"), 1)}
    (home / "models.json").write_text(json.dumps({"models": models}), "utf-8")
    names = ["gw-gpt-next-astra", "team-prod-gpt-next-astra", "router/team-GPT-next-astra:fast", "team-othernext-astra",
             "team-gpt-next-astra-preview", "Exact/Name:x", "gw-QWENEXT-1", "myqwenext-1", "gw-é-new", "gw--next-astra", "-", ""]
    out = subprocess.run([str(binary), "prices", *names], capture_output=True, encoding="utf-8", check=True,
                         env={**os.environ, "FREEHAND_HOME": str(home)}).stdout
    for name, line in zip(names, out.splitlines(), strict=True):
        expected = agent.catalog_pricing(name, models)
        if json.loads(line) != expected:
            return f"{name} in the catalog: python {expected}, blood {line}"
    return None


def compare_models(binary):
    """What a conversation takes over from its model. Every model has the same table behind it, so some of them do."""
    from freehand import modelmetadata, session
    addresses = {"openai": "https://api.openai.com/v1", "anthropic": "https://api.anthropic.com",
                 "google": "https://generativelanguage.googleapis.com/v1beta/openai", "xai": "https://api.x.ai/v1",
                 "amazon-bedrock": "https://bedrock-runtime.eu-west-1.amazonaws.com/openai/v1",
                 "azure": "https://mine.openai.azure.com/openai/v1", "azure-cognitive-services":
                 "https://mine.services.ai.azure.com/openai/v1", "groq": "https://api.groq.com/openai/v1",
                 "mistral": "https://api.mistral.ai/v1", "google-vertex": "https://aiplatform.googleapis.com/v1",
                 "google-vertex-anthropic": "https://europe-west1-aiplatform.googleapis.com/v1"}
    local = "http://127.0.0.1:8080/v1"
    cases = [({"api_base": local}, name) for name in [*session.CONTEXT_WINDOWS, *list(modelmetadata.bundled())[::9]]]
    for service, models in modelmetadata.bundled_efforts().items():
        if service not in addresses and service != "localhost" and ("." not in service or "$" in service):
            continue        # a name that no address can have
        base = addresses.get(service, f"https://{service}:443/v1")
        cases += [({"api_base": base, "reasoning_effort": effort}, name) for i, name in enumerate(models)
                  if len(models) < 12 or i % 12 == 0 for effort in (modelmetadata.LEVELS[i % 6],)]
    openai = "https://api.openai.com/v1"
    cases += [({"api_base": openai, "reasoning_effort": effort}, model) for effort in (*modelmetadata.LEVELS, "odd")
              for model in ("gpt-6-astra", "gpt-5.6-luna", "gpt-4o", "o3", "x/gpt-6-astra@eu", "unheard-of", "")]
    options = {"gpt-6-astra": {"context_window": 5000, "reasoning_effort": "low", "service_tier": None}, "b": {}}
    for defaults in ({}, {"context_window": 7000}, {"max_output_tokens": 9, "reasoning_effort": "max"}):
        for own in (None, {}, options):
            cases += [({"provider": "openai-responses", "api_base": openai, "reasoning_effort": "medium",
                        "model_defaults": defaults, "model_options": own}, model) for model in ("gpt-6-astra", "b")]
            cases += [({"provider": "copilot", "api_base": COPILOT["api_base"], "reasoning_effort": "xhigh",
                        "model_defaults": defaults, "model_options": own}, model) for model in ("auto", "gpt-6-astra")]
    with tempfile.NamedTemporaryFile("w", suffix=".json", encoding="utf-8", delete=False) as file:
        json.dump([{"cfg": cfg, "model": model} for cfg, model in cases], file)
    out = subprocess.run([str(binary), "models", file.name], capture_output=True, encoding="utf-8", check=True).stdout
    os.unlink(file.name)
    problems = []
    for (cfg, model), line in zip(cases, out.splitlines(), strict=True):
        expected = session.model_changes(cfg, model)
        if json.loads(line) != expected:
            problems.append(f"{model} {cfg}: python {expected}, blood {line}")
    return "\n".join(problems[:20]) or None


TARGETS = [(host, model) for host in (
    "openrouter.ai", "api.deepseek.com", "api.moonshot.ai", "api.z.ai", "api.minimax.io", "dashscope.aliyuncs.com",
    "api.mistral.ai", "api.groq.com", "generativelanguage.googleapis.com", "127.0.0.1:8080", "notdeepseek.com")
    for model in (
        "anthropic/claude-opus-5.5", "deepseek-v4-pro", "deepseek-reasoner", "deepseek-flash", "Kimi-K3", "kimi-k2.7-code",
        "kimi-k2.6", "kimi-k2", "glm-5.3", "glm-5.2", "glm-4.7", "MiniMax-M4", "minimax-m3.1-flash", "MiniMax-M3",
        "minimax-m2", "qwen3.8-max", "qwen3-32b", "mistral-large-4", "mistral-medium-3", "devstral-2512",
        "openai/gpt-oss-120b", "gemini-4-neon", "o3", "grok-4.7", "Qwen3-Coder.gguf", "llama")]


def compare_bodies(binary):
    """The requests for every kind of service and model, where a scenario for each would take too long."""
    from types import SimpleNamespace
    from freehand.runtime import providers
    ask = {"command": "ls"}
    ours = [{"type": "message", "role": "user", "content": [{"type": "input_text", "text": "hi"}]},
            {"type": "reasoning", "provider": "openai-chat", "text": "hm"},
            {"type": "function_call", "call_id": "call_0", "name": "bash", "arguments": json.dumps(ask)},
            {"type": "function_call_output", "call_id": "call_0", "output": "a"},
            {"type": "function_call", "call_id": "call_1", "name": "bash", "arguments": json.dumps(ask)},
            {"type": "function_call_output", "call_id": "call_1", "output": "b"},
            {"type": "message", "role": "developer", "content": [{"type": "input_text", "text": "note"}]}]

    def called(k, **more):
        return [{"role": "assistant", "content": "", "tool_calls": [{"id": f"call_{k}", "type": "function", "function": {
            "name": "bash", "arguments": json.dumps(ask)}}], **more},
            {"role": "tool", "tool_call_id": f"call_{k}", "content": "ab"[k]}]
    theirs = [{"role": "user", "content": "hi"}, *called(0, reasoning_content="hm"), *called(1),
              {"role": "user", "content": "note"}]
    configs = [{"provider": "openai-chat", "api_base": f"https://{host}/v1", "model": model, "reasoning_effort": effort,
                "send_reasoning": send} for host, model in TARGETS
               for effort, send in (("high", "auto"), ("none", "auto"), ("max", True), ("low", "off"))]
    folder = Path(tempfile.mkdtemp(prefix="compare-"))
    (folder / "bodies").write_text("".join(json.dumps({"cfg": c, "items": ours}) + "\n" for c in configs), "utf-8")
    run = subprocess.run([str(binary), "bodies", str(folder), str(folder / "bodies")], capture_output=True, text=True,
                         encoding="utf-8", check=True)
    for cfg, line in zip(configs, run.stdout.splitlines(), strict=True):
        agent = SimpleNamespace(cfg=cfg, items=theirs, prompt="prompt", tools=[], meta={}, workdir=str(folder),
                                home=folder)
        expected = json.loads(json.dumps(providers.Chat().body(agent)))
        expected.pop("tools")
        if json.loads(line) != expected:
            return f"{cfg}:\npython {json.dumps(expected)}\nblood  {line}"
    return None


def compare_questions(binary):
    """The tool for questions, and what the model is told after each call that does not wait for the person."""
    from freehand import questions
    one = {"questions": [{"title": "Which one?", "options": ["a", "b é"]}]}
    calls = [
        one, one, {"questions": [{"title": "Another?"}]}, {**one, "append": True},
        {"questions": [{"title": "Third?"}, {"title": "Fourth?", "options": []}], "append": True, "wait": False},
        {"request_id": "0123456789ab", "wait": True}, {"request_id": "0123456789ab"}, {"request_id": " ", "wait": True},
        {"request_id": "x", "wait": True, "questions": []}, {}, {"questions": []}, {"questions": [{}] * 4},
        {"questions": "x"}, {"questions": ["x"]}, {"questions": [{"title": "x", "more": 1}]}, {**one, "wait": "yes"},
        {**one, "append": 1}, {**one, "other": 1}, {"questions": [{"title": "x", "options": "abc"}]},
        {"questions": [{"title": "x", "options": list("abcdefg")}]}, {"questions": [{"title": "two\nlines"}]},
        {"questions": [{"title": "x", "options": [" "]}]}, {"questions": [{"title": "é" * 500}], "append": True},
        {"questions": [{"title": "é" * 501}]}, {"questions": [{"title": 5}]},
    ]
    asked = questions.Questions(threading.RLock(), lambda: None, lambda text: None)
    python = [json.dumps(questions.SPEC)]
    for args in calls:
        try:
            python.append(asked(args, lambda: None))
        except ValueError as exc:
            python.append(str(exc))
    folder = Path(tempfile.mkdtemp(prefix="compare-"))
    (folder / "calls").write_text("".join(json.dumps(c) + "\n" for c in calls), "utf-8")
    done = subprocess.run([str(binary), "questions", str(folder), str(folder / "calls")], capture_output=True, text=True,
                          encoding="utf-8", timeout=60)
    if done.returncode:
        return done.stderr
    # Ids are random; the ones that were asked for by name are not.
    def plain(line):
        line = re.sub(r"[0-9a-f]{12}", lambda m: m[0] if m[0] == "0123456789ab" else "ID", line)
        return json.loads(line) if line.startswith("{") else line
    ours, theirs = [plain(x) for x in done.stdout.splitlines()], [plain(x) for x in python]
    return "\n".join(f"{c}:\n  {p}\n  {b}" for c, p, b in zip(["the tool", *calls], theirs, ours, strict=True)
                     if p != b) or None


def compare_sign_in(binary):
    """Signs in twice and out again with both, playing the browser, and compares what the service got and what is kept."""
    from freehand.runtime import auth

    def visit(url, fake, **answer):
        query = {k: v[0] for k, v in urllib.parse.parse_qs(urllib.parse.urlsplit(url).query).items()}
        fake.nonce = query["nonce"]
        for state, given in (("wrong", {"code": "x"}), (query["state"], answer)):
            target = query["redirect_uri"] + "?" + urllib.parse.urlencode({"state": state, **given})
            try:
                urllib.request.build_opener(urllib.request.ProxyHandler({})).open(target, timeout=10).read()
            except urllib.error.HTTPError:
                pass
        # Each app gives its own name.
        assert query.pop("agent_name_hint", None) in (None, "Freehand", "BloodyHands")
        return {k: "<any>" if k in ("state", "nonce", "code_challenge", "ext_agent_host_id", "redirect_uri") else v
                for k, v in sorted(query.items())}

    def kept(home, fake, seen):
        account = json.loads((home / "auth.json").read_text("utf-8"))["accounts"]["user-1"]
        forms = [{k: "<any>" if k in ("code_verifier", "redirect_uri") else v for k, v in sorted(f.items())}
                 for f in fake.forms]
        ignored = ("expires_at", "saved_at", "ext_agent_host_id", "id_token", "token_type")
        return {"visits": seen, "forms": forms, "revoked": fake.revoked, "issuer": account.pop("issuer") == fake.url,
                "account": {k: v for k, v in sorted(account.items()) if k not in ignored}}

    visits = [{"code": "c1", "client_id": "oaiapp_test"}, {"code": "c2"}]
    results = []
    for which in ("python", "blood"):
        home, fake, seen = Path(tempfile.mkdtemp(prefix="compare-")), FakeAuth(), []
        os.environ["FREEHAND_AUTH_BASE"] = fake.url
        try:
            for answer in visits:
                if which == "python":
                    auth.login(auth.Store(home), notify=lambda _: None, open_browser=lambda url: threading.Thread(
                        target=lambda: seen.append(visit(url, fake, **answer))).start())
                    continue
                run = subprocess.Popen([str(binary), "sign-in", str(home)])
                state = {}
                deadline = time.monotonic() + 20
                while state.get("state") != "waiting" and time.monotonic() < deadline:
                    time.sleep(0.05)
                    if (home / "signin.json").exists():
                        state = json.loads((home / "signin.json").read_text("utf-8"))
                seen.append(visit(state["url"], fake, **answer))
                if run.wait(20):
                    return "the Blood sign-in failed: " + (home / "signin.json").read_text("utf-8")
            results.append(kept(home, fake, seen))
            if which == "python":
                auth.logout(auth.Store(home))
            else:
                subprocess.run([str(binary), "sign-out", str(home)], check=True)
            results[-1]["after"] = kept(home, fake, [])
        finally:
            fake.close()
            os.environ.pop("FREEHAND_AUTH_BASE")
    return None if results[0] == results[1] else f"python {results[0]}\nblood  {results[1]}"


# What the program answers to each step of a sign-in with GitHub.
CODE = {"kind": "device-code", "userCode": "AB12-CD34", "verificationUri": "https://github.com/login/device",
        "expiresIn": 899, "interval": 5}
DEVICE = {
    "agreed": [{"kind": "completed", "result": {"status": "needs-plaintext-consent"}},
               {"kind": "completed", "result": {"status": "completed"}}],
    "slow": [{"kind": "awaiting"}, {"kind": "completed", "result": {"status": "completed"}}],
    "not saved": [{"kind": "completed", "result": {"status": "needs-plaintext-consent"}}],
    "declined": [{"kind": "completed", "result": {"status": "declined"}}],
    "several accounts": [{"kind": "completed", "result": {"status": "needs-account-selection"}}],
    "refused": [{"kind": "error", "message": "secret details"}],
    "expired": [{"error": "The device code expired: secret details"}],
    "failed": [{"error": "secret details"}],
    "another page": [],
}
PYTHON_DEVICE = """
import json, sys
from freehand.runtime import copilot
seen = []
for what, data in (("login", {"allow_plaintext": True}), ("logout", None)):
    try:
        copilot.invoke(what, notify=seen.append, timeout=30, data=data)
        ended = "done"
    except copilot.CopilotError as exc:
        ended = "failed"
    print(json.dumps([what, ended, seen[-1]["login"] if seen and what == "login" else None, copilot.cached_status()]))
"""


def compare_device_sign_in(binary):
    """Signs in and out through the scripted program, and compares what it is asked and what is kept."""
    def run(which, name):
        folder = Path(tempfile.mkdtemp(prefix="compare-"))
        home = folder / "home"
        begin = {**CODE, "verificationUri": "https://example.com/device"} if name == "another page" else CODE
        env = {**os.environ, **copilot_env(folder, {"answers": {
            "account.deviceCodeLogin.begin": {"flowId": "f1", "step": begin},
            "account.deviceCodeLogin.advance": DEVICE[name], "account.deviceCodeLogin.cancel": None}}),
            "FREEHAND_HOME": str(home), "PYTHONUTF8": "1"}
        if which == "python":
            home.mkdir()
            done = subprocess.run([sys.executable, "-c", PYTHON_DEVICE], env=env, capture_output=True, text=True, timeout=60)
            said = [json.loads(line) for line in done.stdout.splitlines()]
        else:
            said = []
            for what in ("login", "logout"):
                done = subprocess.run([str(binary), "copilot-sign-" + ("in" if what == "login" else "out"), str(home)],
                                      env=env, capture_output=True, text=True, timeout=60)
                state = json.loads((home / "signin.json").read_text("utf-8"))
                assert "secret" not in json.dumps(state), state
                kept = home / "copilot-status.json"
                said.append([what, state["state"] if what == "login" else "done", None,
                             json.loads(kept.read_text("utf-8")) if kept.exists() else {}])
        return [[*s[:2], s[3]] for s in said], copilot_requests(folder)

    problems = []
    for name in DEVICE:
        with concurrent.futures.ThreadPoolExecutor(2) as pool:
            python, blood = pool.map(lambda w: run(w, name), ("python", "blood"))
        assert (python[0][0][1] == "done") == (name in ("agreed", "slow")), python
        if python != blood:
            problems.append(f"{name}:\n  {python}\n  {blood}")
    return "\n".join(problems) or None


WINDOW = {"usedPercent": 4, "windowDurationMins": 300, "resetsAt": 1796487151}
PLANS = {
    "two windows": {"result": {"rateLimits": {}, "rateLimitsByLimitId": {"codex": {
        "planType": "plus", "primary": WINDOW, "secondary": {**WINDOW, "usedPercent": 41.5, "resetsAt": None}}}}},
    "the older form": {"result": {"rateLimits": {"planType": None, "secondary": {"usedPercent": 130}}}},
    "nothing": {"result": {"rateLimits": {"primary": {"usedPercent": None}}}},
    "signed out": {"error": {"code": -32603, "message": "failed to fetch: 401 Unauthorized; é\nbody=secret"}},
    "an error": {"error": {"code": -32603, "message": "x" * 300}},
    "an error without words": {"error": {"code": -32603}},
    "no answer": None,
}


def compare_settings(binary):
    """Which advanced settings of a connection are accepted, for all models and for one."""
    from freehand import workbench
    values = [None, 0, 1, -1, 0.5, 100, 101, 86400, 86400.5, 86_400_000, 86_400_001, False, 5.0, 5.5, 1023, 1024, 4_000_000, 4_000_001, 100_000_000, 100_000_001, 2 ** 64, True, "", "9",
              "priority", "two words", "a\u00a0b", "x" * 100, "x" * 101, "x" * 1001, "\u00e9" * 100, [], [1], {},
              {"temperature": 0.7}]
    names = ("context_window", "max_output_tokens", "image_max_bytes", "service_tier", "request_extra", "reasoning_effort",
             "bash_timeout_s", "retry_budget_s", "request_max_retries", "stream_max_retries", "stream_idle_timeout_ms",
             "unbounded_connection_retries", "shell_environment_policy")
    cases = [{name: value} for name in names for value in values]
    cases += [{"model_options": {"m": case}} for case in cases]
    cases += [{"model_options": v} for v in (None, {}, [], "m", {"": {}}, {"m": None}, {"m": 3}, {"x" * 1001: {}},
              {"m": {"model": "n"}}, {"m": {"model_options": {}}}, {str(i): {} for i in range(200)},
              {str(i): {} for i in range(201)})]
    base = "https://gateway.example/v1"
    cases += [{"gateway": v} for v in (None, {}, [], "x", {"api_base": base}, {"api_base": "gateway"}, {"api_base": 3},
              {"api_base": base + "/?a=1"}, {"api_base": "http://gateway.example/v1"}, {"api_base": base, "other": 1},
              {"api_base": "http://127.0.0.1:4000/v1/", "api_key_env": "GATEWAY_KEY", "accounts": {"gw-": "team"},
               "anthropic_api_base": base}, {"api_base": base, "anthropic_api_base": None}, {"api_base": base, "accounts": []},
              {"api_base": base, "accounts": {"gw-": 1}}, {"api_base": base, "accounts": {str(i): "" for i in range(100)}},
              {"api_base": base, "accounts": {str(i): "" for i in range(101)}}, {"api_base": base, "accounts": None},
              *({"api_base": base, "model_providers": rules} for rules in (
                  None, {}, [], {"": "openai-chat"}, {"a*b": "anthropic"}, {"a**": "anthropic"}, {" a": "anthropic"},
                  {"x": "copilot"}, {"x": {}}, {"x" * 1000: "anthropic"}, {"x" * 1001: "anthropic"},
                  {"*": "openai-chat", "team/é-*": "anthropic", "m": "openai-responses"})),
              {"api_base": base, "api_key_env": "A B"}, {"api_base": base, "api_key_env": ""}, {"api_base": base, "api_key_env": None})]
    file = Path(tempfile.mkdtemp(prefix="compare-")) / "settings.json"
    file.write_text(json.dumps(cases), "utf-8")
    out = subprocess.run([str(binary), "settings", str(file)], capture_output=True, encoding="utf-8", check=True).stdout
    problems = []
    for case, got in zip(cases, out.splitlines(), strict=True):
        try:
            workbench.validate_advanced(case)
            want = "true"
        except workbench.WorkbenchError:
            want = "false"
        if got != want:
            problems.append(f"{json.dumps(case)[:100]}: python {want}, blood {got}")
    return "\n".join(problems) or None


def compare_routes(binary):
    """Where a gateway sends each model."""
    from freehand import session
    names = ["gpt-6-astra", "gw-claude-opus-5-5", "claude", "gemini-4-neon", "google/gemini-x", "claude-gemini-1", "", "GEMINI-4",
             "gw-prod-kimi-k3.1-pro", "vendor/DeepSeek-R1", "gw-Qwen3-Coder", "team/GLM-5", "llama3.2:latest", "qwq-32b",
             "meta-llama/Llama-3.3-70B-Instruct", "microsoft/Phi-4", "openai/gpt-oss-20b", "mixtral-8x7b", "openai/o3",
             "notqwen3", "gw-llamatic", "ophi-4", "deepseek-team/gpt-6", "private@team-minimax", "gw-unlisted",
             "gw-private-a", "gw-private-kimi-k3", "gw-GPT-OSS", "x_grok", "Claude-x", "é-phi", "phi@x/y", "chatglm:1"]
    gateways = [{"api_base": base, **more} for base in (
        "http://127.0.0.1:4000/v1", "http://127.0.0.1:4000/v1/", "https://g.example", "https://g.example/v1/v1") for more in (
        {}, {"accounts": {"gw-": "team"}, "api_key_env": "K"}, {"anthropic_api_base": "https://claude.example"},
        {"model_providers": {"gw-*": "openai-chat", "gw-private-*": "anthropic", "gw-private-kimi-k3": "openai-responses"}},
        {"model_providers": {"*": "anthropic", "openai/*": "openai-chat"}})]
    cases = [{"gateway": g, "model": n} for g in gateways for n in names]
    file = Path(tempfile.mkdtemp(prefix="compare-")) / "routes.json"
    file.write_text(json.dumps(cases), "utf-8")
    out = subprocess.run([str(binary), "routes", str(file)], capture_output=True, encoding="utf-8", check=True).stdout
    for case, line in zip(cases, out.splitlines(), strict=True):
        want = session.gateway_route(case["model"], case["gateway"])
        want.pop("api_key_env")                       # a connection knows the name of its key by itself
        if json.loads(line) != want:
            return f"{case}: python {want}, blood {line}"
    return None


def compare_choices(binary):
    """Which lists of chosen models and which icons of a connection are accepted, and what is saved of a list."""
    from freehand import connections
    from freehand.workbench import WorkbenchError
    lists = [[], ["a", " b ", "a", "", "  "], ["a\nb"], ["a\x7fb"], ["x" * 1000], ["x" * 1001], ["é/ü"],
             [f"m{i}" for i in range(1000)], [f"m{i}" for i in range(1001)], [f"m{i % 9}" for i in range(2000)],
             [f"{i:0>990}" for i in range(100)], [f"{i:0>996}" for i in range(100)], [f"{i:0>997}" for i in range(100)]]
    texts = ["", "A", "é", "AB", "ABC", " A", "A ", "a\n", "\x00", "\u00a0", "\u200b", "\u00ad", "\u202e", "\u2066", "\ue000", "\ufeff", "🦊", "🦊x", "漢字", "\x85", "\x7f"]
    colors = ["#2563eb", "#2563EB", "#2563e", "2563eb0", "#2563eg", "#2563eb0", "red", ""]
    icons = [{"text": t, "color": "#2563eb"} for t in texts] + [{"text": "A", "color": c} for c in colors]
    cases = [{"models": x} for x in lists] + icons
    file = Path(tempfile.mkdtemp(prefix="compare-")) / "choices.json"
    file.write_text(json.dumps(cases), "utf-8")
    out = subprocess.run([str(binary), "models-and-icons", str(file)], capture_output=True, encoding="utf-8",
                         check=True).stdout
    problems = []
    for case, got in zip(cases, out.split("\n")[:-1], strict=True):
        if "models" in case:
            try:
                want = connections.clean_models(case["models"])
            except WorkbenchError:
                want = "refused"
            got = got if got == "refused" else json.loads(got)
        else:
            want, got = connections.valid_icon(case), got == "true"
        if got != want:
            problems.append(f"{json.dumps(case)[:80]}: python {str(want)[:80]}, blood {str(got)[:80]}")
    return "\n".join(problems) or None


def compare_brands(binary):
    """The icon of every name that the tables know, of what services make of them, and of some that nobody knows."""
    from freehand import modelicons
    data = modelicons.index()
    known = [*data["models"], *data["families"], *data["heads"], *data["icons"], *set(data["models"].values())]
    names = [*known, *(f"acme-dev-{n}-20260101" for n in known), *(f"{m}/{n}" for n, m in data["models"].items()),
             *(f"x-ai/{n[:-1]}:free" for n in known), *(f"{n}-9-preview-2026-01-02" for n in data["families"]),
             "", "/", "~", "a/", "Claude_Opus 5.5", "~anthropic/claude-latest", "Qwen/Qwen3-30B", "qwen", "my-model",
             "xiaomi/unknown", "2025-01-02", "gpt-2025-01-02", "x-01-02", "\u00c9cole/L\u00e9o", "openai/", "m1", "vertexai",
             "xai", "groq/llama-3.3-70b-versatile", "meta-llama/new-thing", "deepseek-r9-0528-exp-free", "latest"]
    file = Path(tempfile.mkdtemp(prefix="compare-")) / "names.json"
    file.write_text(json.dumps(names), "utf-8")
    out = subprocess.run([str(binary), "brands", str(file)], capture_output=True, encoding="utf-8", check=True).stdout
    return "\n".join(f"{name}: python {want!r}, blood {got!r}" for name, got in zip(names, out.split("\n")[:-1], strict=True)
                     if got != (want := modelicons.icon_for(name)))[:2000] or None


def compare_limits(binary):
    """What is left of a ChatGPT plan, as a scripted Codex tells it. "manage" and the like are the page's own text."""
    problems = []
    folder = Path(tempfile.mkdtemp(prefix="compare-"))
    program = fake_copilot.program(folder / "bin", "codex = fake_codex:main")
    for name, reply in PLANS.items():
        seen = []
        for which in ("python", "blood"):
            log = folder / f"{which}-{name}.log"
            (folder / "plan.json").write_text(json.dumps({"log": str(log), "reply": reply}))
            env = {**os.environ, "FAKE_CODEX": str(folder / "plan.json"), "PYTHONPATH": str(Path(__file__).parent.resolve()),
                   "PATH": str(program.parent) + os.pathsep + os.environ["PATH"]}
            if which == "blood":
                got = json.loads(subprocess.run([str(binary), "limits", "-"], env=env, capture_output=True,
                                                encoding="utf-8", check=True).stdout)
            else:
                got = json.loads(subprocess.run(
                    [sys.executable, "-c", "import json; from freehand import limits; print(json.dumps(limits.chatgpt()))"],
                    env={**env, "PYTHONPATH": os.pathsep.join((str(REPO / "src"), env["PYTHONPATH"]))},
                    capture_output=True, encoding="utf-8", check=True).stdout)
            got = {k: v for k, v in got.items() if k not in ("source", "manage", "service", "login")}
            seen.append((got, log.read_text("utf-8").splitlines()))
        if seen[0] != seen[1]:
            problems.append(f"{name}:\n  python {seen[0]}\n  blood  {seen[1]}")
    fake_copilot.program(folder / "bin", "npm = fake_codex:npm")
    for ended in ([0, "a warning"], [1, "\n".join(f"line {i}" for i in range(9)) + "\n"], [1, ""]):
        seen = []
        for which in ("python", "blood"):
            log = folder / f"{which}-npm-{ended[0]}-{len(ended[1])}.log"
            (folder / "plan.json").write_text(json.dumps({"log": str(log), "npm": ended}))
            env = {**os.environ, "FAKE_CODEX": str(folder / "plan.json"), "PYTHONPATH": str(Path(__file__).parent.resolve()),
                   "PATH": str(program.parent) + os.pathsep + os.environ["PATH"]}
            if which == "blood":
                got = json.loads(subprocess.run([str(binary), "limits", "install"], env=env, capture_output=True,
                                                encoding="utf-8", check=True).stdout)
            else:
                got = json.loads(subprocess.run(
                    [sys.executable, "-c", "import json; from freehand import limits; print(json.dumps(limits.install_codex()))"],
                    env={**env, "PYTHONPATH": os.pathsep.join((str(REPO / "src"), env["PYTHONPATH"]))},
                    capture_output=True, encoding="utf-8", check=True).stdout)
                got = "" if got["ok"] else got["detail"]
            seen.append((got, log.read_text("utf-8").splitlines()))
        if seen[0] != seen[1]:
            problems.append(f"npm {ended}:\n  python {seen[0]}\n  blood  {seen[1]}")
    return "\n".join(problems) or None


def some_catalog():
    """A catalog in the form of models.dev's, with what makes its entries differ from one service to another."""
    pick = random.Random(7)
    names = ["new-model", "maker/new-model", "lab/open-model", "open-model", "a/b/deep", "deep", "gpt-6-astra", "Big_One",
             "x@eu", "claude-opus-9", "anthropic/claude-opus-9", "é$model", "gemini-9-pro", "only/here", "two words"]
    hosts = [None, "https://api.one.example/v1", "https://API.one.example:8443/v2", "https://two.example/openai"]
    out = {}
    for i in range(40):
        models = {}
        for name in pick.sample(names, 6):
            info = {"name": name.title(), "limit": {k: pick.choice([0, 4096, 128000, 200000, 2 * 10**8])
                                                    for k in ("context", "output") if pick.random() < .8}}
            if pick.random() < .8:
                cost = {"input": pick.choice([0, 1, 1.25, 8]), "output": pick.choice([2, 10, 0.42])}
                cost.update({k: pick.choice([0.1, 3]) for k in ("cache_read", "cache_write") if pick.random() < .5})
                cost["tiers"] = [{"input": 3, "output": 9, "tier": {"type": pick.choice(["context", "context", "time"]),
                                                                       "size": 200000 + k}} for k in range(pick.randrange(3))]
                info["cost"] = cost
            if pick.random() < .7:
                info["canonical_model_id"] = f"{pick.choice(['service-1', 'service-2', 'lab'])}/{name}"
            if pick.random() < .7:
                info["reasoning_options"] = pick.choice([
                    [], [{"type": "toggle"}], [{"type": "budget"}], [{"type": "effort", "values": ["low", "high", "odd"]}],
                    [{"type": "effort", "values": ["max", "medium", "none"]}, {"type": "toggle"}]])
            if pick.random() < .4:
                info["modalities"] = {"input": pick.choice([[], ["text"], ["text", "image"]])}
            if pick.random() < .4:
                info["reasoning"] = pick.random() < .5
            models[name] = info
        out[f"service-{i}"] = {"models": models, **({"api": host} if (host := pick.choice(hosts)) else {})}
    return {**out, "openai": {"models": {"gpt-6-astra": {"limit": {"context": 99000}, "reasoning_options": [
        {"type": "effort", "values": ["low", "max"]}]}}}, "broken": {"models": None}, "none": 1}


# What Python takes from the catalog. It runs by itself, because its home holds for the whole process.
PYTHON_CATALOG = """
import json, sys
from pathlib import Path
from freehand import session
from freehand.runtime import agent
session.sync_catalog(sys.argv[1])
cases = json.loads(Path(sys.argv[2]).read_text("utf-8"))
print(json.dumps([session.model_changes(c["cfg"], c["model"]) for c in cases]))
names = json.loads(sys.argv[3])
rates = [agent.PRICING.get(agent.base_model(n)) or agent.cached_pricing(n) for n in names]
print(json.dumps([{**r, "long_above": r.get("long_above", agent.LONG_CONTEXT_ABOVE)} if r and r.get("long") else r
                  for r in rates]))
"""


def compare_catalog(binary):
    """What each keeps of the public catalog of models, and what a conversation then takes from it."""
    raw = some_catalog()
    asked = []

    class Handler(BaseHTTPRequestHandler):
        def do_GET(self):
            asked.append(self.path)
            self.send_response(200 if self.path == "/api.json" else 500)
            self.end_headers()
            self.wfile.write(json.dumps(raw).encode())

        def log_message(self, *args):
            pass

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    url = f"http://127.0.0.1:{server.server_port}"
    folder = Path(tempfile.mkdtemp(prefix="compare-"))
    homes = {who: folder / who for who in ("python", "blood")}
    old = {"catalog_synced": 5, "models": {"gone": {"context_window": 7}, "deep": {"context_window": 1}}}
    for home in homes.values():
        home.mkdir()
        (home / "models.json").write_text(json.dumps(old), "utf-8")
    cached, settings = homes["blood"] / "models.json", homes["blood"] / "settings.json"

    def run(who, *command):
        env = {**os.environ, "FREEHAND_HOME": str(homes[who]), "PYTHONPATH": str(REPO / "src"), "PYTHONUTF8": "1"}
        return subprocess.run([str(x) for x in command], env=env, capture_output=True, encoding="utf-8",
                              check=True).stdout.splitlines()

    try:
        settings.write_text(json.dumps({"model_catalog_url": None}))
        run("blood", binary, "catalog", "-")
        settings.write_text(json.dumps({"model_catalog_url": f"{url}/broken"}))
        run("blood", binary, "catalog", "-")
        run("blood", binary, "catalog", "-")                       # a failure counts for an hour
        failed = json.loads(cached.read_text("utf-8"))
        if asked != ["/broken"] or failed["models"] != old["models"] or not failed["catalog_tried"]:
            return f"after a failure: {asked} {failed}"
        cached.write_text(json.dumps(old), "utf-8")
        settings.write_text(json.dumps({"model_catalog_url": f"{url}/api.json"}))
        run("blood", binary, "catalog", "-")
        run("blood", binary, "catalog", "-")
        if asked != ["/broken", "/api.json"]:
            return f"a fresh copy was read again: {asked}"
        names = [*{n: 1 for s in raw.values() if isinstance(s, dict) for n in s["models"] or {}}, "gone", "gw/claude-opus-9",
                 "unheard-of", "gemini-2.5-pro"]
        cases = [{"cfg": {"api_base": base, "reasoning_effort": effort}, "model": name} for name in names for base in (
            "https://api.one.example/v1", "https://two.example/x", "https://api.openai.com/v1", "http://127.0.0.1:8080/v1")
            for effort in ("medium", "max")]
        (folder / "cases").write_text(json.dumps(cases), "utf-8")
        python = [json.loads(x) for x in run("python", sys.executable, "-c", PYTHON_CATALOG, f"{url}/api.json",
                                             folder / "cases", json.dumps(names))]
        kept = []
        for home in homes.values():
            data = json.loads((home / "models.json").read_text("utf-8"))
            models = {n: {k: m[k] for k in ("context_window", "pricing") if k in m} for n, m in data["models"].items()}
            kept.append(json.dumps([{n: m for n, m in models.items() if m}, data["efforts"]], indent=1, sort_keys=True,
                                   ensure_ascii=False).splitlines())
        if kept[0] != kept[1]:
            return "\n".join(list(difflib.unified_diff(*kept, "python", "blood", n=2, lineterm=""))[:40])
        blood = [[json.loads(x) for x in run("blood", binary, "models", folder / "cases")],
                 [json.loads(x) for x in run("blood", binary, "prices", *names)]]
        for what, theirs, ours in zip((cases, names), python, blood, strict=True):
            for case, expected, got in zip(what, theirs, ours, strict=True):
                if got != expected:
                    return f"{case}: python {expected}, blood {got}"
        return None
    finally:
        server.shutdown()


TABLES = {"model catalog": compare_catalog, "sign-in": compare_sign_in, "copilot sign-in": compare_device_sign_in, "prices": compare_prices,
          "models": compare_models, "plan limits": compare_limits, "connection settings": compare_settings,
          "gateway routes": compare_routes,
          "chosen models and icons": compare_choices, "brand icons": compare_brands,
          "request bodies": compare_bodies, "questions": compare_questions}


def main():
    binary, names = Path(sys.argv[1]).resolve(), sys.argv[2:] or [*SCENARIOS, *TABLES]
    failed = 0
    with concurrent.futures.ThreadPoolExecutor(max(1, (os.cpu_count() or 2) // 2)) as pool:
        for name, problem in zip(names, pool.map(
                lambda n: TABLES[n](binary) if n in TABLES else compare(n, binary), names)):
            failed += problem is not None
            print(f"DIFFERENT  {name}\n{problem}\n" if problem else f"same       {name}", flush=True)
    print(f"{len(names) - failed} of {len(names)} the same")
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
