# BloodyHands

[FreeHand](https://github.com/microsoft/FreeHand) rewritten in [Blood](https://github.com/anomalyco/blood) as a native
desktop app. Not affiliated with or endorsed by Microsoft.

Everything outside this folder is upstream's and is never edited here, so upstream merges cleanly. The exceptions are in
`.github/`: `README.md` (the page that visitors see), `AGENTS.md` (the guide for coding agents), `RELEASING.md` and
`workflows/bloodyhands.yml`.

| Folder or file | What it holds |
| --- | --- |
| `agent/` | The model loop, the bash tool and the session files, with no interface |
| `app/` | The window, and the process that it starts for each turn |
| `mcp/` | MCP servers: their settings, how to reach them, and signing in to them |
| `providers/` | Saved connections, the services known by name, and the ChatGPT sign-in |
| `compare/` | Runs the Python and Blood agents on the same scripted sessions and compares them |
| `git/` | Git status, commits and branches, and the file checkpoints that undo a turn |
| `terminal/` | The built-in terminal: the shells, and the drawer that shows them |
| `upstream/` | Lists the ported upstream files that changed since they were ported |
| `ported.toml` | Which upstream files are ported, and the commit each port matches |

Run these from this folder, with Blood 0.0.26:

```sh
blood check && blood lint && blood test
blood run bloodyhands.main
blood build bloodyhands.main -o /tmp/bloodyhands && python3 app/turn_test.py /tmp/bloodyhands
python3 mcp/mcp_test.py /tmp/bloodyhands
python3 preview/preview_test.py /tmp/bloodyhands
pip install "anthropic>=1.13,<2"    # in a virtual environment, for the next line
blood build compare.main -o /tmp/compare && python3 compare/compare.py /tmp/compare
blood run upstream.main            # what changed on origin/main since each file was ported
```

The app keeps its settings, API keys and conversations in `~/.bloodyhands` (or `BLOODYHANDS_HOME`), apart from
FreeHand's own folder. Closing the window stops the agent. Commands run in bash, so on Windows it needs Git for Windows.

To publish a release, follow [`.github/RELEASING.md`](../.github/RELEASING.md).

The window follows FreeHand's look. The logo is BloodyHands' own: its pictures are in `app/logo`, and
`python3 app/logo/embed.py` puts them in the program after a change. The lettering is EB Garamond (SIL Open Font
License), as outlines.

On Linux, the window needs Clang 19, `wgpu-native` v29 and some system libraries: the workflow has the list.
