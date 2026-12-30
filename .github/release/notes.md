The first release of BloodyHands, a native desktop port of Microsoft's [FreeHand](https://github.com/microsoft/FreeHand) to [Blood](https://github.com/anomalyco/blood).

## Which FreeHand this matches

This release follows FreeHand up to commit [`8b7d30c`](https://github.com/microsoft/FreeHand/commit/8b7d30c6de336daa043fc203f3238b60e95a489d) (30 December 2026): "Resolve synced model prices behind gateway prefixes (#1347)".

That is [19 commits after FreeHand v0.2.2](https://github.com/microsoft/FreeHand/compare/v0.2.2...8b7d30c6de336daa043fc203f3238b60e95a489d), hence the "plus" in the name. It is not a one-to-one copy. Among the parts left out are:

- the command line, headless runs, the daemon and the web server
- update checks and automatic restarts

[`blood/ported.toml`](https://github.com/nlz242/BloodyHands/blob/v.0.2.2.plus/blood/ported.toml) lists each ported file, the FreeHand commit it matches, and what was left out of it.

## Before you try it

This is experimental software in an experimental language.

- **There is no sandbox.** The model's commands run with your permissions, and nothing asks first.
- **Blood is early pre-alpha, and its encryption is unaudited.** Use a separate API key with a low spending limit, or a model on your own computer.

The [README](https://github.com/nlz242/BloodyHands/blob/v.0.2.2.plus/.github/README.md) says more about what works and what is little tested.

## Downloads

- **Windows (x86-64):** install [Git for Windows](https://git-scm.com/download/win), unzip `bloodyhands-windows-x86_64.zip` and open `bloodyhands.exe`. It is not signed, so Windows may warn you.
- **Linux (x86-64):** `bloodyhands-linux-x86_64.tar.gz` was built on Ubuntu 24.04. It needs `wgpu-native` v29.0.1.1 and the system libraries that the README points to.

There is no macOS build. The app's About page shows its own version number, 0.0.7.

Both programs are the ones that [this build](https://github.com/nlz242/BloodyHands/actions/runs/52809369766) tested, from commit d1a37fa09e78b28630c535a8bbadd698933edc4b. `SHA256SUMS` has their checksums.

BloodyHands is a personal project, not affiliated with or endorsed by Microsoft or the authors of Blood.
