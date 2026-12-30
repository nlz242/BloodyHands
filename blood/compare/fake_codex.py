"""A scripted stand-in for the Codex CLI's app server. FAKE_CODEX names a JSON file: {"log": FILE, "reply": {...}}, or a
reply of null to stop without an answer. What was asked is appended to the log.
"""
import json
import os
import sys
from pathlib import Path


def main():
    plan = json.loads(Path(os.environ["FAKE_CODEX"]).read_text("utf-8"))
    for line in sys.stdin:
        message = json.loads(line)
        message.get("params", {}).pop("clientInfo", None)       # each agent gives its own name
        with open(plan["log"], "a", encoding="utf-8") as log:
            log.write(json.dumps([sys.argv[1:], message]) + "\n")
        if "id" not in message:
            continue
        print("not JSON")
        print(json.dumps({"method": "noise"}), flush=True)
        last = message["method"] == "account/rateLimits/read"
        if last and plan["reply"] is None:
            return 0
        print(json.dumps({"id": message["id"], **(plan["reply"] if last else {"result": {}})}), flush=True)
    return 0


def npm():
    """Stands in for npm: installs nothing, and ends as the plan's "npm" says: [EXIT CODE, ERROR OUTPUT]."""
    plan = json.loads(Path(os.environ["FAKE_CODEX"]).read_text("utf-8"))
    with open(plan["log"], "a", encoding="utf-8") as log:
        log.write(json.dumps(sys.argv[1:]) + "\n")
    print("output")
    sys.stderr.write(plan["npm"][1])
    return plan["npm"][0]


if __name__ == "__main__":
    sys.exit(main())
