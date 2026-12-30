# BloodyHands

[FreeHand](https://github.com/microsoft/FreeHand) rewritten in [Blood](https://github.com/anomalyco/blood) as a native
desktop app. Not affiliated with or endorsed by Microsoft.

Everything outside this folder, except `.github/workflows/bloodyhands.yml`, is upstream's and is never edited here, so
upstream merges cleanly.

| Folder or file | What it holds |
| --- | --- |
| `agent/` | The model loop, the bash tool and the session files, with no interface |
| `app/` | The window and its screens |
| `compare/` | Runs the Python and Blood agents on the same scripted sessions and compares them |
| `upstream/` | Lists the ported upstream files that changed since they were ported |
| `ported.toml` | Which upstream files are ported, and the commit each port matches |

Run these from this folder, with Blood 0.0.26:

```sh
blood check && blood lint && blood test
blood run bloodyhands.main
blood build compare.main -o /tmp/compare && python3 compare/compare.py /tmp/compare
blood run upstream.main            # what changed on origin/main since each file was ported
```

On Linux, the window needs Clang 19, `wgpu-native` v29 and some system libraries: the workflow has the list.
