# BloodyHands

[FreeHand](https://github.com/microsoft/FreeHand) rewritten in [Blood](https://github.com/anomalyco/blood) as a native
desktop app. Not affiliated with or endorsed by Microsoft.

Everything outside this folder, except `.github/workflows/bloodyhands.yml`, is upstream's and is never edited here, so
upstream merges cleanly.

| Folder or file | What it holds |
| --- | --- |
| `app/` | The window and its screens |
| `upstream/` | Lists the ported upstream files that changed since they were ported |
| `ported.toml` | Which upstream files are ported, and the commit each port matches |

Run these from this folder, with Blood 0.0.26:

```sh
blood check && blood lint && blood test
blood run bloodyhands.main
blood run upstream.main            # compares with origin/main
```

On Linux, the window needs Clang 19, `wgpu-native` v29 and some system libraries: the workflow has the list.
