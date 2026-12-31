<p align="center">
  <picture>
    <source media="(prefers-color-scheme: dark)" srcset="../blood/app/logo/logo-on-dark.svg">
    <img src="../blood/app/logo/logo-on-light.svg" alt="BloodyHands" width="480">
  </picture>
</p>

<p align="center"><b>An experimental app, written in an experimental language, to learn that language.</b></p>

BloodyHands is a port of Microsoft's [FreeHand](https://github.com/microsoft/FreeHand), a coding agent, from Python to
[Blood](https://blood-lang.org). It is a native desktop app: you describe a task, and a model of your choice works on it
by running commands on your computer.

Its purpose is to learn to work with Blood by building something real with it. If you want an agent for everyday work,
use [FreeHand](https://github.com/microsoft/FreeHand) itself.

![The BloodyHands window: a conversation about a small Blood project, with the changed file beside it](../blood/docs/window.png)

<p align="center"><sub>The app on Linux. The model's replies in this picture are scripted; the commands and the changes are real.</sub></p>

## Before you try it

> [!WARNING]
> **Do not rely on BloodyHands for anything important.**
>
> - **There is no sandbox.** The model's commands run with your permissions, and nothing asks first. Use a container or a
>   virtual machine for code you do not trust.
> - **Blood is early pre-alpha.** Its authors say not to use it in production, and that it will change without backward
>   compatibility before 1.0.
> - **The encryption is unaudited.** Blood's TLS carries your API keys and conversations to the model's service. Use a
>   separate key with a low spending limit, or a model on your own computer.

BloodyHands is a personal project. It is not affiliated with or endorsed by Microsoft or the authors of Blood.

## What works

- Conversations with models from OpenAI, Anthropic and other services, or from a local server with an OpenAI-compatible
  API
- Files, changes, Git, a terminal and a preview of local sites, next to the conversation
- Undo for the files that a turn changed, and going back to an earlier message
- MCP servers, skills and `AGENTS.md`

The goal is everything FreeHand's desktop app does, without its command line. These parts are known to be missing or
little tested:

- Signing in with a Google account, gateways that need an account, and sending a message into a reply that is still
  running have only been tested against stand-ins for those services.
- The interface comes in 16 languages, but texts that FreeHand does not have are only translated into French.
- There are no automatic updates.
- Linux and Windows builds are tested on every change. macOS has never been tried.

## Try it

**On Windows,** the quickest way is [the latest release](https://github.com/nlz242/BloodyHands/releases/latest), whose
notes say which FreeHand commit it matches:

1. Install [Git for Windows](https://git-scm.com/download/win). The agent runs its commands in Git Bash.
2. Download `bloodyhands-windows-x86_64.zip`, unzip it and open `bloodyhands.exe`. The program is not signed, so Windows
   may warn you about it.

Builds of newer changes are under
[Actions](https://github.com/nlz242/BloodyHands/actions/workflows/bloodyhands.yml?query=branch%3Ablood+is%3Asuccess), at
the bottom of each run's page. Downloading those needs a GitHub account.

**From source,** you need Blood **0.0.28**, because other versions may not compile this code:

- **Linux (x86-64):** the window also needs Clang 19, `wgpu-native` v29 and some system libraries. The `linux` job of
  [the build workflow](workflows/bloodyhands.yml) has the exact commands for Ubuntu 24.04. Set `BLOOD_CC=clang-19`.
- **Windows (x86-64):** follow [Blood's Windows guide](https://github.com/anomalyco/blood/blob/v0.0.28/docs/windows-bootstrap.md)
  for the C++ tools. The `windows` job of the same workflow shows each step.

```sh
git clone -b blood https://github.com/nlz242/BloodyHands.git
cd BloodyHands/blood
blood run bloodyhands.main
```

Then open **Settings > Models** and add a connection. Settings, keys and conversations stay in `~/.bloodyhands`, apart
from FreeHand's own folder.

## Reading the code to learn Blood

All the Blood code is in [`blood/`](../blood), and [its README](../blood/README.md) lists the folders and the test
commands. Some places to start:

| To see | Read |
| --- | --- |
| Functions that declare what they touch (`needs`) and how they fail (`fails`) | [`agent/shell.blood`](../blood/agent/shell.blood), which runs the agent's commands |
| A test that replaces the disk with one in memory | [`mcp/mcp_tests.blood`](../blood/mcp/mcp_tests.blood) |
| JSON code made by the compiler with `@derive` | [`app/about.blood`](../blood/app/about.blood) |
| A native window | [`app/view.blood`](../blood/app/view.blood) and [`app/chat.blood`](../blood/app/chat.blood) |
| Calling C | [`app/clip.c`](../blood/app/clip.c) and [`app/package.blood`](../blood/app/package.blood) |

The Python original is in [`src/`](../src), so you can read both versions of the same thing side by side.
[`blood/ported.toml`](../blood/ported.toml) says which Python file became which Blood files.

## How this repository is laid out

- The `blood` branch has the port. Everything of ours is in `blood/`, apart from this page, its
  build workflow, the [guide for coding agents](AGENTS.md) and [how to publish a release](RELEASING.md).
- The `main` branch is a copy of FreeHand's.
- FreeHand's own files stay unedited on both, so that its updates merge cleanly. That includes the
  [README at the root](../README.md) and the [docs](../docs), which describe the Python version. The one exception
  is the `on:` block of its CI workflow, which no longer starts on a pull request, a push or a release:
  [the build workflow](workflows/bloodyhands.yml) checks every change instead, on Linux and Windows.

## License and credits

FreeHand is by Microsoft, under the [MIT license](../LICENSE), and BloodyHands is under the same license. Notices for
other work included here are in [THIRD_PARTY_NOTICES.md](../THIRD_PARTY_NOTICES.md). Blood is made by
[its own authors](https://github.com/anomalyco/blood).
