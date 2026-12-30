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

from fake_ws import FakeResponsesWS  # noqa: E402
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


def a_message_into_a_reply_that_breaks(tmp: Path):
    """A response that ended is paid for, also when the one that has the message breaks off. The message is kept."""
    api = FakeResponsesWS([{"output": [say("Half.")], "hold": True, "continue": [object()]},
                           {"output": [say("Again.")], "hold": True, "continue": [say("Fine.")]}])
    api.httpd.handle_error = lambda *_: None        # the fake cannot write object(), so it falls silent there
    session = session_in(tmp, api.url)
    config = json.loads(read(session / "config.json"))
    (session / "config.json").write_text(json.dumps({**config, "mid_turn_steering": True,
                                                      "stream_idle_timeout_ms": 1500}), encoding="utf-8")
    turn = start(session, tmp / "home", "Talk")
    assert api.holding.wait(20)
    leave(session, "1", "Shorter")
    assert turn.wait(60) == 0
    assert done(session)["status"] == "replied", done(session)
    assert [x["input"] for x in api.steers] == ["Shorter", "Shorter"] and not api.http, api.steers
    meta = json.loads(read(session / ".state/meta.json"))
    assert (meta["model_calls"], meta["input_tokens"]) == (3, 320), meta
    assert json.dumps(json.loads(read(session / "transcript.json"))).count("Shorter") == 1
    assert not list((session / ".state/inbox").iterdir())
    api.close()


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


def questions(session: Path) -> list:
    raw = read(session / ".state/questions.json")
    return json.loads(raw) if raw else []


def questions_for_the_person(tmp: Path):
    """The model goes on after one question and waits for the next; the window's answers reach it both ways."""
    ask = {"questions": [{"title": "Which colour?", "options": ["red", "blue"]}]}
    wait = {"questions": [{"title": "How big?"}], "append": True, "wait": True}
    api = FakeResponses([[call("request_user_input", 1, **ask)], [call("request_user_input", 2, **wait)],
                         [say("Thanks.")], [say("Again.")]])
    session = session_in(tmp, api.url)
    (session / "prompt.md").write_text("Tool: bash.\n")
    turn = start(session, tmp / "home", "Begin")
    wait_for("question", lambda: any(q["wait"] for q in questions(session)))
    first, second = questions(session)
    assert [q["title"] for q in first["questions"]] == ["Which colour?"] and not first["wait"], first
    # What the window writes for a model that waits.
    (session / ".state/questions.json").write_text(json.dumps([first, {**second, "answers": ["big, é"],
                                                                       "state": "answered"}]))
    assert turn.wait(60) == 0 and done(session)["summary"] == "Thanks.", done(session)
    assert "Tools: bash, request_user_input." in api.requests[0]["instructions"]
    assert "## Progress updates" in api.requests[0]["instructions"]
    assert [t["name"] for t in api.requests[0]["tools"]] == ["bash", "request_user_input"]
    told = [json.loads(i["output"]) for i in api.requests[-1]["input"] if i.get("type") == "function_call_output"]
    assert told[0] == {"status": "pending", "request_id": first["id"]}, told
    assert told[1]["answers"] == [{"question": "How big?", "answer": "big, é"}], told
    # Nobody began to answer the first one.
    assert questions(session) == []
    (tmp / "home/settings.json").write_text(json.dumps({"request_user_input": False, "progress_updates": False}))
    assert start(session, tmp / "home", "And now?").wait(60) == 0
    assert [t["name"] for t in api.requests[-1]["tools"]] == ["bash"]
    assert "Tool: bash." in api.requests[-1]["instructions"] and "Progress" not in api.requests[-1]["instructions"]
    api.close()


def stop_while_it_asks(tmp: Path):
    api = FakeResponses([[call("request_user_input", 1, questions=[{"title": "Go on?"}], wait=True)], [say("No.")]])
    session = session_in(tmp, api.url)
    turn = start(session, tmp / "home", "Begin")
    wait_for("question", lambda: questions(session))
    (session / ".state/stop").write_text("")
    assert turn.wait(20) == 0 and done(session)["status"] == "interrupted", done(session)
    assert questions(session) == [] and len(api.requests) == 1
    api.close()


def title_and_suggestion(tmp: Path):
    api = FakeResponses([[say("Done: the parser reads é.")], [say('**Title: "Fix the parser"**')], [say("Run the tests")]])
    home, session = tmp / "home", tmp / "home/sessions/s1"
    made = session_in(tmp, api.url)
    session.parent.mkdir()
    made.rename(session)
    info = {"id": session.name, "title": "please fix the parser", "title_from": "message"}
    (session / "session.json").write_text(json.dumps(info))
    assert start(session, home, "please fix the parser").wait(60) == 0
    before = {n: read(session / n) for n in ("transcript.json", "log/journal.jsonl", ".state/meta.json", "config.json")}
    named = job(home, chore="Title", session=session.name)
    assert named["text"] == "Fix the parser" and not named["problem"], named
    assert json.loads(read(session / "session.json")) == {"id": session.name, "title": "Fix the parser"}
    # A name stays.
    assert job(home, chore="Title", session=session.name)["text"] == "" and len(api.requests) == 2
    assert job(home, chore="Suggest", session=session.name)["text"] == "Run the tests"
    assert job(home, chore="Suggest", session=session.name)["text"] == "" and len(api.requests) == 3
    assert not any(r.get("tools") for r in api.requests[1:])
    assert api.requests[2]["max_output_tokens"] == 512 and "Done: the parser reads é." in json.dumps(
        api.requests[2], ensure_ascii=False)
    assert before == {n: read(session / n) for n in before}
    assert not list((home / "jobs").glob("*.aside"))
    api.close()


def job(home: Path, **question) -> dict:
    """What the window's Git and Changes pages ask for, each in a process of its own."""
    (home / "jobs").mkdir(exist_ok=True)
    (home / "jobs/ab12.ask").write_text(json.dumps(question), encoding="utf-8")
    env = os.environ | {"BLOODYHANDS_HOME": str(home)}
    assert subprocess.run([EXE, "--job", "ab12"], env=env, timeout=60).returncode == 0
    answer = json.loads((home / "jobs/ab12.answer").read_text(encoding="utf-8"))
    (home / "jobs/ab12.answer").unlink()
    return answer


def undo_and_going_back(tmp: Path):
    api = FakeResponses([[call("bash", 1, command="echo one > a.txt")], [say("Made it.")],
                         [say("Nothing to do.")],
                         [call("bash", 1, command="echo two > a.txt; echo b > b.txt")], [say("Changed it.")],
                         [say("Noted.")], [say("Another way.")]])
    home, project = tmp / "home", tmp / "project"
    session = home / "sessions/s1"
    project.mkdir()
    (tmp / "made").mkdir()
    made = make_session(tmp / "made", api.url, workdir=str(project))
    session.parent.mkdir(parents=True)
    made.rename(session)
    (session / "log").mkdir(exist_ok=True)

    def ask(message):
        assert start(session, home, message).wait(60) == 0
        assert done(session)["status"] == "replied", done(session)

    def journal(kind):
        return [r for r in map(json.loads, read(session / "log/journal.jsonl").splitlines()) if r["kind"] == kind]

    def checkpoints():
        return json.loads(read(session / "snapshots.json") or "[]")

    ask("Make a file")
    first = journal("changes")[0]
    assert [(f["path"], f["status"]) for f in first["files"]] == [("a.txt", "A")], first
    ask("Is there more?")
    # A turn without commands does not wait for its checkpoint, which is closed as soon as it is there.
    wait_for("end of the second checkpoint", lambda: len(checkpoints()) == 2 and checkpoints()[1]["end"])
    (project / "mine.txt").write_text("my own")
    ask("Change it")
    assert (project / "a.txt").read_text() == "two\n"
    asked = json.loads(read(session / "messages.json"))
    assert [a["text"] for a in asked] == ["Make a file", "Is there more?", "Change it"]
    assert [a["commit"] for a in asked] == [c["commit"] for c in checkpoints()]

    here = {"folder": str(project), "session": "s1"}
    now = job(home, chore="Changes", **here)
    assert now["label"] == "Change it" and "+two" in now["diff"]["patch"], now
    assert [f["path"] for f in now["diff"]["files"]] == ["a.txt", "b.txt"]
    done_ = job(home, chore="Undo", **here)
    assert not done_["problem"] and sorted(c["path"] for c in done_["undone"]["changes"]) == ["a.txt", "b.txt"]
    assert (project / "a.txt").read_text() == "one\n" and not (project / "b.txt").exists()
    ask("Thanks")
    assert "the user undid the file changes" in json.dumps(api.requests[-1])

    # A branch holds the conversation up to a reply, and leaves this one as it is.
    before = {name: read(session / name) for name in ("transcript.json", "log/journal.jsonl")}
    new = job(home, chore="Branch", n=1, **here)
    assert not new["problem"], new
    twig = home / "sessions" / new["text"]
    assert [a["text"] for a in json.loads(read(twig / "messages.json"))] == ["Make a file", "Is there more?"]
    assert "(branch)" in json.loads(read(twig / "session.json"))["title"]
    assert start(twig, home, "Do it differently").wait(60) == 0
    assert done(twig)["status"] == "replied", done(twig)
    sent = json.dumps(api.requests[-1])
    assert "Nothing to do." in sent and "Do it differently" in sent and "Change it" not in sent, sent
    assert before == {name: read(session / name) for name in before}
    whole = job(home, chore="Branch", n=3, **here)
    assert json.loads(read(home / "sessions" / whole["text"] / "transcript.json")) == json.loads(before["transcript.json"])

    seen = job(home, chore="Preview", n=0, **here)
    assert [(f["path"], f["status"]) for f in seen["preview"]] == [("a.txt", "A")], seen
    back = job(home, chore="Rewind", n=0, files=True, **here)
    assert back["text"] == "Make a file" and not back["problem"], back
    # The files that the person made are not the agent's to remove.
    assert [p.name for p in project.iterdir()] == ["mine.txt"]
    assert json.loads(read(session / "transcript.json"))["items"] == []
    assert json.loads(read(session / "messages.json")) == [] and checkpoints() == []
    assert journal("rewind")[0]["users"] == 0
    api.close()


for test in (the_models_of_a_service, a_turn_and_the_next, undo_and_going_back, what_a_folder_adds,
             messages_while_it_works, messages_after_a_stop, questions_for_the_person,
             stop_while_it_asks, title_and_suggestion, stop_during_a_command, stop_during_a_reply,
             a_message_into_a_reply_that_breaks):
    # The names of tests can follow the program's, to run only those.
    if sys.argv[2:] and test.__name__ not in sys.argv[2:]:
        continue
    with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as folder:
        test(Path(folder))
    print("ok", test.__name__)
