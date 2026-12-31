# Guide for agents working on BloodyHands

BloodyHands is [FreeHand](https://github.com/microsoft/FreeHand), Microsoft's Python coding agent, rewritten in
[Blood](https://github.com/anomalyco/blood) as a native desktop app. It exists to learn Blood by building something
real. The goal is everything FreeHand's desktop app does, with the same look, and without its command line or web
server.

This repository holds two programs. **The [`AGENTS.md` at the root](../AGENTS.md) is FreeHand's** and is about the
Python code: its commands (`uv`, `pytest`) and its layout do not apply to the port. For work in `blood/`, follow this
file. These of its rules hold here too: lines of at most 120 characters, comments that say why and not what, no real
model API in a test, no credentials in logs or fixtures, and no change to what the model sees unless it was asked for.

## Rules

1. **Never edit FreeHand's files.** The port must take FreeHand's updates often, and that only stays easy while its
   files are untouched. Ours are `blood/`, and in `.github/`: `README.md`, `AGENTS.md`, `RELEASING.md` and
   `workflows/bloodyhands.yml`. One change of ours sits inside FreeHand's files: the `on:` block of
   `workflows/ci.yml`, whose checks no longer start on their own. Keep that block as small as it is, so that
   FreeHand's updates merge. If FreeHand's code seems wrong, port it as it is and say so.
2. **Python is the specification.** Read the original before you port or fix anything, and match what it does, its
   mistakes included. Write a difference made on purpose into `blood/ported.toml`, next to the file it concerns.
3. **Branch from `blood`, and open pull requests into `blood`.** `main` is a copy of FreeHand's `main` and takes no work
   of ours. Merging, moving `main` and publishing a release are the owner's decisions.
4. **The repository is public.** Keep keys, personal paths and names of private machines out of code, tests, pictures
   and pull requests.

## Technologies

| What | Used for |
| --- | --- |
| Blood **0.0.26**, pinned in `blood/workspace.blood` and in the workflow | All of the app. Other versions may not compile it |
| Blood's own packages: `ui`, `http`, `pty`, `vt`, `md`, `syntax`, `svg`... | Window, network, terminal, rich text. `blood/package.lock` pins them |
| `wgpu-native` v29 and Clang 19 | Drawing and building on Linux. Windows draws with its own libraries, and builds with Visual Studio's tools |
| Python 3, with FreeHand's code and its fake services from `tests/` | Tests, and the scripts that write data files. The app never runs it |
| C, only `blood/app/clip.c` | Reading HTML from the clipboard on Windows |
| Git, and Git Bash on Windows | The Git pages and undo, and the shell that the model's commands run in |
| An installed Edge, Chrome or Chromium | The Preview page, driven without a window, because `ui` has no web view |

Blood is young, so do not guess its syntax or library from other languages. Read `blood guide`, `blood guide std`, and
the skill that comes with the toolchain: `~/.blood/toolchains/v0.0.26/share/skill/SKILL.md`.

## Setting up

The two jobs of [`workflows/bloodyhands.yml`](workflows/bloodyhands.yml) are the exact recipes for Ubuntu 24.04 and
Windows. For Blood alone, on Linux:

```sh
curl -fsSL -o install.sh https://raw.githubusercontent.com/anomalyco/blood/v0.0.26/tools/install/install.sh
sh install.sh --version 0.0.26
export PATH="$HOME/.blood/bin:$PATH" BLOOD_CC=clang-19
```

Clone with full history. In a shallow clone, the report of FreeHand's changes lists files that did not change.

## How the code is structured

`blood/` is a workspace with one package per folder.

- **`agent/`** is the port of `src/freehand/runtime/`: the model loop, the bash tool, session files and one file per
  model API. The transcript is always kept as OpenAI Responses items, and the other APIs get a translation.
- **`providers/`, `mcp/`, `git/`** hold connections and sign-in, MCP servers, and Git with the checkpoints of undo. None
  of these, nor `agent/`, knows about the window.
- **`terminal/`** and **`preview/`** are the built-in terminal and the preview of local sites.
- **`app/`** is the window. `state.blood` has the `State`, the messages (`Msg`) and `update`; `view.blood` draws a
  `State`; `worker.blood` does what touches the disk or starts programs. Drawing and `update` stay free of slow work.
- **`words/`** has the interface's texts in 16 languages.
- **`compare/`** and **`upstream/`** are tools, not part of the app: the comparison with Python, and the report of what
  FreeHand changed.

The program starts itself again for work that may take time: `--turn` for each turn of the model, `--job` for Git and
undo, `--checkpoint` before files change, `mcp` when the model calls an MCP server. `app/main.blood` has the full list.
These processes and the window talk through files in the app's folder, `~/.bloodyhands`. Set `BLOODYHANDS_HOME` to a
temporary folder whenever you run the app for a test, so that it never touches someone's real conversations and keys.

These files are written by scripts, so change their source and run the script:

| File | Script | Source |
| --- | --- | --- |
| `words/lists.blood` | `words/build.py` | FreeHand's catalogs, and `words/own/*.json` for texts that only we have |
| `agent/model_data.blood` | `agent/model_data.py` | `src/freehand/model-metadata.json` |
| `providers/brand_data.blood` | `providers/brand_data.py` | `src/freehand/model-icons.json` |
| `app/logo_data.blood` | `app/logo/embed.py` (needs Pillow) | The pictures in `app/logo/` |

After adding or changing a text in the interface, run `python3 words/build.py`. `python3 words/build.py missing fr`
lists what has no French translation.

## How we prove that the port works like the original

**The comparison** is the main proof. `compare/compare.py` starts FreeHand's own fake model services, gives the Python
agent and the Blood agent the same scripted session, and compares what each did: the requests it sent, the transcript,
the counters (tokens, cost, turns), the journal, the exit status and the files its commands wrote. Tables of cases also
compare prices, model limits, request bodies, connection settings, gateway routes, icons and sign-in. It runs the Python
code of this repository as it is, so when a FreeHand update changes something covered here, the comparison shows it.

**The ledger**, `ported.toml`, says which FreeHand file became which Blood files, the FreeHand commit that the port
matches, and what was left out. `blood run upstream.main` lists the ported files that changed on `origin/main` since.

**The other tests** cover what the comparison cannot, because it has no window:

| Test | What it checks |
| --- | --- |
| `blood test` | Units, and the window's state and pages, in the `*_tests.blood` files next to the code |
| `app/turn_test.py` | The built program: whole turns, stopping, questions, undo, going back, branching |
| `mcp/mcp_test.py` | MCP servers and their sign-in against fake servers. Its cases follow FreeHand's `tests/test_mcp*.py` |
| `preview/preview_test.py` | The preview, with the browser installed on the computer |
| `words/build.py check` | That the lists of texts are up to date |

Know the limits of this proof. The look was compared with FreeHand by eye, not by a test. Services are scripted
stand-ins, so a green run does not show that a real account works. Most of FreeHand's own tests import the Python code
directly and cannot run against this program.

When you port or fix something the agent does, add a scenario to `SCENARIOS` or a case to `TABLES` in `compare.py`.
Everything else gets a test in one of the files above. A bug fix starts with a test that fails without it.

## Commands

Run these in `blood/`. On Windows, use `python` and name the outputs `.exe`.

```sh
blood check && blood lint                       # lint fails on warnings; its "advice" lines are fine
blood test                                      # everything
blood test words                                # one package
blood test -k "relative link"                   # tests whose name contains this
python3 words/build.py check

python3 -m venv /tmp/py                         # once, for the comparison
/tmp/py/bin/pip install "anthropic>=1.13,<2" "microsoft-copilot-sdk==2.0.6" "google-auth[requests]>=2,<3" cryptography
blood build compare.main -o /tmp/compare
/tmp/py/bin/python compare/compare.py /tmp/compare                               # everything
/tmp/py/bin/python compare/compare.py /tmp/compare "tool call, then reply"       # only the scenarios named

blood build bloodyhands.main -o /tmp/bloodyhands
python3 app/turn_test.py /tmp/bloodyhands       # names of its test functions can follow, to run only those
python3 mcp/mcp_test.py /tmp/bloodyhands
python3 preview/preview_test.py /tmp/bloodyhands
/tmp/bloodyhands --headless-render /tmp/window.png --frames 5       # a picture of the window, without a screen
```

While you iterate, run only what your change touches. Before a pull request, run what the `linux` job runs. The same
workflow then builds and tests on Linux and Windows.

## Pull requests

- Keep FreeHand's [template](PULL_REQUEST_TEMPLATE.md), and write "N/A" where a line is about the Python code. Attach a
  picture when the window changes.
- Only the BloodyHands workflow runs for a pull request. Its `linux` and `windows` jobs build the app, run `blood test`,
  compare it with the Python version, and check the workflow files themselves; those are the checks that count.
- FreeHand's `CI` workflow starts only when someone runs it from the Actions tab. No pull request, push or release
  starts it, so its jobs (macOS included) never wait on a change of ours; run it before merging an update from
  FreeHand when the Python code needs checking. `tests/test_port_ci.py` keeps that routing in place.
- Update "What works" and the known gaps in [`README.md`](README.md) when a feature arrives, and `ported.toml` when more
  of a FreeHand file is ported.
- Pin every action in a workflow to a full commit, as FreeHand's checks ask.

## Taking FreeHand's updates

1. On a branch from `blood`: `git remote add upstream https://github.com/microsoft/FreeHand.git`,
   `git fetch upstream main`, `git merge upstream/main`. A conflict means that a file of FreeHand's was edited here:
   take FreeHand's version.
2. In `blood/`, `blood run upstream.main -- upstream/main` lists the ported files that changed, with their commits. Read
   each change with `git diff <commit in ported.toml> upstream/main -- <file>`. Also look for new files, which the
   report cannot know.
3. Port what concerns the app. Fixes to the command line, the web page's HTML, the daemon and FreeHand's updater have no
   counterpart here.
4. Run the scripts of the table above whose source changed, then all the tests.
5. Put FreeHand's new full commit in every `[[port]]` of `ported.toml`, once all of them are looked at.
6. Merge that pull request with a **merge commit, never a squash**, so that Git knows FreeHand's history is in. `main`
   is then moved forward to the same FreeHand commit.

## Releases

A release is named after the FreeHand version it matches, and publishes the exact builds that CI tested. Read
[`RELEASING.md`](RELEASING.md) before you create any tag: a pushed tag that begins with `v` starts FreeHand's own
release to PyPI.

## Known traps

- `std.path.parent` and `std.path.join` follow POSIX rules even on Windows. Use `agent.parent`, `agent.join` and
  `agent.native`, also in tests that compare paths.
- GitHub's Windows machine has short folder names (`RUNNER~1`) in its temporary folder, while Git prints the long form.
  `gitflow.real` expands them.
- `ui.desktop` cannot be linked on Windows in 0.0.26. The file dialog and pasted pictures go through PowerShell there.
- Blood's TLS speaks version 1.3 only, ignores `SSL_CERT_FILE` and is unaudited.
- Every write to `auth.json` goes through the lock in `agent/signin.blood`, or a renewed token can be lost.
- An `agent.Agent` may own a process, so each `Agent.open` needs a `close()`.
- A new package from Blood's own set goes in the folder's `package.blood`, then run `blood pkg lock`.
- Code that deletes for good keeps a workspace when any conversation cannot be read or still works in it: see
  `needs_workspace` in `app/store.blood`.
