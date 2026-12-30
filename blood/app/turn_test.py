"""Runs the window's turns, without the window, against upstream's fake service.

    blood build bloodyhands.main -o OUT && python app/turn_test.py OUT

It checks what the window relies on: the reply appears while it arrives, a turn ends soon after `stop` appears, and
`done.json` says how it ended.
"""
from __future__ import annotations

import base64
import hashlib
import json
import os
import subprocess
import sys
import tempfile
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "tests"))

from fakes import FakeResponses, call, make_session, say  # noqa: E402

EXE = str(Path(sys.argv[1]).resolve())


def start(session: Path, home: Path, message: str, pictures=()) -> subprocess.Popen:
    (session / ".state").mkdir(exist_ok=True)
    (session / ".state/message.json").write_text(json.dumps({"text": message, "pictures": pictures}))
    env = {k: v for k, v in os.environ.items() if not k.endswith("_API_KEY")} | {"BLOODYHANDS_HOME": str(home)}
    return subprocess.Popen([EXE, "--turn", str(session)], env=env)


def done(session: Path) -> dict:
    return json.loads((session / ".state/done.json").read_text(encoding="utf-8"))


def wait_for(what: str, ready, seconds=20):
    end = time.monotonic() + seconds
    while not ready():
        assert time.monotonic() < end, f"no {what} after {seconds} s"
        time.sleep(0.02)


def read(path: Path) -> str:
    return path.read_text(encoding="utf-8") if path.exists() else ""


def session_in(tmp: Path, url: str) -> Path:
    """A session whose key is only in the app's own file."""
    (tmp / "home").mkdir()
    (tmp / "home/auth.json").write_text(json.dumps({"api_keys": {"SAVED_KEY": "saved"}}), encoding="utf-8")
    return make_session(tmp, url, api_key_env="SAVED_KEY")


def a_turn_and_the_next(tmp: Path):
    api = FakeResponses([[call("bash", 1, command="echo made > made.txt")], [say("All done.")], [say("Again.")]])
    session = session_in(tmp, api.url)
    assert start(session, tmp / "home", "Make a file").wait(60) == 0
    assert done(session) == {"status": "replied", "summary": "All done."}, done(session)
    assert start(session, tmp / "home", "And now?").wait(60) == 0
    assert done(session)["summary"] == "Again."
    first, last = json.dumps(api.requests[0]), json.dumps(api.requests[-1])
    assert "<environment>" in first and "Make a file" in first
    assert last.count("<environment>") == 1 and "Make a file" in last and "And now?" in last
    api.close()


def what_a_folder_adds(tmp: Path):
    """AGENTS.md and skills go in the first message, a project's only when the conversation was started as trusted."""
    (tmp / "home/skills/notes").mkdir(parents=True)
    (tmp / "home/skills/notes/SKILL.md").write_text("---\nname: notes\ndescription: Write notes\n---\n")
    (tmp / "home/AGENTS.md").write_text("Mine: be brief.")
    project = tmp / "project"
    (project / ".git").mkdir(parents=True)
    (project / ".agents/skills/ship").mkdir(parents=True)
    (project / ".agents/skills/ship/SKILL.md").write_text("---\nname: ship\ndescription: Ship it\n---\n")
    (project / "AGENTS.md").write_text("Outer rule.")
    (project / "sub").mkdir()
    (project / "sub/CLAUDE.md").write_text("Inner rule, é.", encoding="utf-8")
    for trusted in (True, False):
        api = FakeResponses([[say("Fine.")]])
        session = make_session(tmp / str(trusted), api.url, workdir=str(project / "sub"), project_instructions=trusted)
        assert start(session, tmp / "home", "Hello").wait(60) == 0, done(session)
        sent = json.dumps(api.requests[0], ensure_ascii=False)
        assert "Mine: be brief." in sent and "- notes: Write notes" in sent
        found = "Outer rule." in sent, "Inner rule, é." in sent, "- ship: Ship it" in sent
        assert found == (trusted,) * 3, (trusted, found)
        if trusted:
            assert sent.index("Mine:") < sent.index("Outer") < sent.index("Inner") < sent.index("- notes")
        api.close()


PNG = base64.b64decode("iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR42mNk+M9QDwADhgGAWjR9awAAAABJRU5ErkJggg==")


def leave(session: Path, name: str, text: str, after=False, pictures=()):
    """Leaves a message as the window does: whole at once."""
    box = session / ".state/inbox"
    box.mkdir(exist_ok=True)
    (box / f"{name}.new").write_text(json.dumps({"after": after, "text": text, "pictures": pictures}))
    (box / f"{name}.new").rename(box / f"{name}.json")


def users(request: dict) -> list:
    return [item for item in request["input"] if item.get("role") == "user"]


def messages_while_it_works(tmp: Path):
    """One for the next step is in the next request; one for the end starts an answer of its own."""
    api = FakeResponses([[call("bash", 1, command="echo begun; sleep 2")], [say("Both.")], [say("Then this.")]])
    session = session_in(tmp, api.url)
    name = "freehand-image:" + hashlib.sha256(PNG).hexdigest()
    (session / "image-blobs").mkdir()
    (session / "image-blobs" / name.split(":")[1]).write_bytes(PNG)
    turn = start(session, tmp / "home", "Begin", [name])
    wait_for("output", lambda: any("\nbegun" in read(p) for p in (session / "log/outputs").glob("*.txt")))
    leave(session, "1", "At the end", after=True)
    leave(session, "2", "And é", pictures=[name])
    assert turn.wait(60) == 0
    assert done(session) == {"status": "replied", "summary": "Then this."}, done(session)
    sent = [json.dumps(users(r), ensure_ascii=False) for r in api.requests]
    picture = "data:image/png;base64," + base64.b64encode(PNG).decode()
    assert len(sent) == 3 and sent[0].count(picture) == 1, sent
    assert "And é" in sent[1] and sent[1].count(picture) == 2 and "At the end" not in sent[1], sent[1]
    assert sent[2].index("And é") < sent[2].index("At the end")
    assert not list((session / ".state/inbox").iterdir())
    # The files name the pictures and do not repeat them.
    assert name in read(session / "transcript.json") and picture not in read(session / "transcript.json")
    log = [json.loads(line) for line in read(session / "log/journal.jsonl").splitlines()]
    assert [r.get("pictures") for r in log if r["kind"] == "user"] == [[name], [name], None], log
    api.close()


def messages_after_a_stop(tmp: Path):
    api = FakeResponses([[call("bash", 1, command="echo begun; sleep 60")], [say("Not asked for.")]])
    session = session_in(tmp, api.url)
    turn = start(session, tmp / "home", "Wait")
    wait_for("output", lambda: any("\nbegun" in read(p) for p in (session / "log/outputs").glob("*.txt")))
    leave(session, "1", "Later", after=True)
    (session / ".state/stop").write_text("")
    assert turn.wait(10) == 0
    # It is left for the window, which gives it back to the person.
    assert len(api.requests) == 1 and (session / ".state/inbox/1.json").exists()
    api.close()


def stop_during_a_command(tmp: Path):
    api = FakeResponses([[call("bash", 1, command="echo begun; sleep 60; echo ended")], [say("Not asked for.")]])
    session = session_in(tmp, api.url)
    turn = start(session, tmp / "home", "Wait")
    wait_for("output", lambda: any("\nbegun" in read(p) for p in (session / "log/outputs").glob("*.txt")))
    (session / ".state/stop").write_text("")
    began = time.monotonic()
    assert turn.wait(10) == 0
    assert time.monotonic() - began < 5
    assert done(session)["status"] == "interrupted", done(session)
    assert len(api.requests) == 1
    # The conversation goes on from there.
    (session / ".state/stop").unlink()
    assert start(session, tmp / "home", "Go on").wait(60) == 0
    assert done(session)["status"] == "replied"
    api.close()


def stop_during_a_reply(tmp: Path):
    finish = threading.Event()

    class Slow(BaseHTTPRequestHandler):
        def log_message(self, *args):
            pass

        def do_POST(self):
            self.rfile.read(int(self.headers["Content-Length"]))
            assert self.headers["Authorization"] == "Bearer saved"
            self.send_response(200)
            self.send_header("Content-Type", "text/event-stream")
            self.end_headers()
            for text in ("Half ", "an answer"):
                event = {"type": "response.output_text.delta", "output_index": 0, "content_index": 0, "delta": text}
                self.wfile.write(f"data: {json.dumps(event)}\n\n".encode())
                self.wfile.flush()
            finish.wait(30)

    server = ThreadingHTTPServer(("127.0.0.1", 0), Slow)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    session = session_in(tmp, f"http://127.0.0.1:{server.server_address[1]}")
    turn = start(session, tmp / "home", "Talk")
    wait_for("live text", lambda: read(session / ".state/live.txt") == "Half an answer")
    assert turn.poll() is None
    (session / ".state/stop").write_text("")
    assert turn.wait(5) == 0
    assert done(session)["status"] == "interrupted", done(session)
    finish.set()
    server.shutdown()


def the_models_of_a_service(tmp: Path):
    seen = []

    class Lists(BaseHTTPRequestHandler):
        def log_message(self, *args):
            pass

        def do_GET(self):
            seen.append((self.path, self.headers["Authorization"]))
            body = json.dumps({"object": "list", "data": [{"id": "local-model"}]}).encode()
            self.send_response(200 if self.path.startswith("/v1/") else 404)
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

    server = ThreadingHTTPServer(("127.0.0.1", 0), Lists)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    base = f"http://127.0.0.1:{server.server_address[1]}"
    home = tmp / "home"
    home.mkdir()
    (home / "auth.json").write_text(json.dumps({"api_keys": {f"{base}/v1": "local", "OPENAI_API_KEY": "secret"}}))

    def ask(address):
        (home / "settings.json").write_text(json.dumps({"model": "m", "api_base": address}), encoding="utf-8")
        env = os.environ | {"BLOODYHANDS_HOME": str(home), "OPENAI_API_KEY": "secret"}
        assert subprocess.run([EXE, "--models", "current"], env=env, timeout=30).returncode == 0
        return json.loads((home / "models/current.json").read_text(encoding="utf-8"))

    assert ask(f"{base}/v1/")["models"] == ["local-model"]
    assert "does not list" in ask(base)["problem"]
    # The key goes only to the address that it was saved for.
    assert seen == [("/v1/models", "Bearer local"), ("/models", None)], seen
    server.shutdown()
    server.server_close()
    assert "Nothing answers" in ask(base)["problem"], ask(base)


for test in (the_models_of_a_service, a_turn_and_the_next, what_a_folder_adds, messages_while_it_works,
             messages_after_a_stop, stop_during_a_command, stop_during_a_reply):
    with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as folder:
        test(Path(folder))
    print("ok", test.__name__)
