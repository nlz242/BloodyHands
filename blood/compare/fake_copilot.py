"""A scripted stand-in for GitHub's Copilot program, which speaks its protocol: JSON-RPC with Content-Length headers.

FAKE_COPILOT names a JSON file: {"log": FILE, "turns": [[EVENT...]...], "answers": {METHOD: RESULT}}. Each turn's events
are sent once its session is asked for a reply. An answer may be {"error": TEXT}, a list whose items are used one after
the other, or null for no answer at all. What was asked is appended to the log, one [method, params] per line.
"""
import json
import os
import sys
from pathlib import Path

POLICY = {"source": "none", "serverManaged": False, "deviceManaged": False, "clientManaged": False,
          "policyHelperManaged": False, "policyHelperCapabilities": {"structuredFailure": True, "recheck": True},
          "failClosed": False, "sandboxEnabledByUndeterminedPolicy": False, "bypassPermissionsDisabled": False,
          "managedKeys": [], "permissionsContext": {"failClosed": False}}
# What each event always has. Python's SDK drops an event that lacks any of it.
EVENTS = {
    "assistant.turn_start": {"turnId": "0"},
    "assistant.message_delta": {"messageId": "m"},
    "assistant.reasoning_delta": {"reasoningId": "r"},
    "assistant.usage": {"model": "gpt-6-astra", "duration": 9, "initiator": "agent"},
    "assistant.message": {"messageId": "m", "turnId": "0", "toolRequests": []},
    "session.usage_info": {"currentTokens": 57, "messagesLength": 2},
    "session.error": {"message": "limit"},
}
PLAN = {
    "connect": {"ok": True, "protocolVersion": 4, "version": "1.0.119"},
    "auth.getStatus": {"isAuthenticated": True, "login": "octo"},
    "models.list": {"models": [
        {"id": "gpt-6-astra", "name": "GPT-6 Astra", "capabilities": {
            "supports": {"reasoningEffort": True}, "limits": {"max_context_window_tokens": 200000}}},
        {"id": "plain", "name": "Plain", "capabilities": {
            "supports": {"reasoningEffort": False}, "limits": {"max_context_window_tokens": 200000}}}]},
    "session.options.update": {"success": True},
    "session.managedSettings.get": POLICY,
    "session.history.importConversation": None,
    "session.metadata.getContextAttribution": {"contextAttribution": {
        "totalTokens": 700, "modelId": "gpt-6-astra", "modelSource": "selected", "promptTokenLimit": 120000,
        "limit": 128000, "bufferTokens": 6400, "compactionThreshold": 102400, "entries": [], "compactions": {"count": 0},
        "categories": {"systemPrompt": 7, "customInstructions": 0, "systemTools": 43, "mcpTools": 0, "messages": 7,
                       "freeSpace": 121543, "buffer": 6400}}},
    "session.sendMessages": {"messageIds": []},
    "session.abort": {"success": True},
    "session.delete": {"success": True},
    "account.logoutCurrent": True,
}


def program(folder, what="copilot = fake_copilot:main"):
    """An executable that runs a function of a file here, whose folder must be in PYTHONPATH. Windows starts only .exe files, which pip
    knows how to make from a script."""
    from pip._vendor.distlib.scripts import ScriptMaker
    folder.mkdir(parents=True, exist_ok=True)
    maker = ScriptMaker(None, str(folder))
    maker.variants = {""}
    return Path(maker.make(what)[0])


def main():
    plan = json.loads(Path(os.environ["FAKE_COPILOT"]).read_text("utf-8"))
    answers = {**PLAN, **plan.get("answers", {})}
    counts = Path(plan["log"] + ".count")       # a program that is started again goes on with the script
    used = json.loads(counts.read_text()) if counts.exists() else {}

    def step(name):
        used[name] = used.get(name, 0) + 1
        counts.write_text(json.dumps(used))
        return used[name] - 1

    def send(message):
        raw = json.dumps({"jsonrpc": "2.0", **message}).encode()
        sys.stdout.buffer.write(b"Content-Length: %d\r\n\r\n" % len(raw) + raw)
        sys.stdout.buffer.flush()

    while True:
        size = None
        while (line := sys.stdin.buffer.readline()).strip():
            if line.lower().startswith(b"content-length:"):
                size = int(line.split(b":")[1])
        if size is None:
            return 0
        message = json.loads(sys.stdin.buffer.read(size))
        method, params = message["method"], message.get("params") or {}
        with open(plan["log"], "a", encoding="utf-8") as log:
            log.write(json.dumps([method, params]) + "\n")
        if method == "session.create":
            answers[method] = {"sessionId": params["sessionId"]}
        answer = answers.get(method, {})
        if isinstance(answer, list):
            answer = answer[min(step(method), len(answer) - 1)]
        if isinstance(answer, dict) and "silent" in answer:
            continue
        if isinstance(answer, dict) and "error" in answer:
            send({"id": message["id"], "error": {"code": -32603, "message": answer["error"]}})
            continue
        if method == "session.create":
            send({"id": message["id"], "result": answer})
            events = plan.get("on_create", [])
        else:
            send({"id": message["id"], "result": answer})
            turns = plan.get("turns") or [[]]
            events = turns[min(step("turns"), len(turns) - 1)] if method == "session.sendMessages" else []
        for kind, data in events:
            send({"method": "session.event", "params": {"sessionId": params.get("sessionId"), "event": {
                "type": kind, "data": {**EVENTS.get(kind, {}), **data}, "id": "00000000-0000-4000-8000-000000000001", "parentId": None,
                "timestamp": "2026-01-01T00:00:00.000Z"}}})
        if method == "runtime.shutdown":
            return 0


if __name__ == "__main__":
    sys.exit(main())
