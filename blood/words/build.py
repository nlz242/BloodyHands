"""Makes the lists of words from upstream's catalogs and our own.

    python words/build.py            writes words/lists.blood
    python words/build.py check      fails when that file is out of date
    python words/build.py missing fr prints the texts of the app that have no translation

The texts are those in the app's code. Upstream's catalogs (src/freehand/web) are used as they are where they have the
same words; what only this app says is in words/own/LANGUAGE.json.
"""
from __future__ import annotations

import json
import re
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[1]
# The window's own code, and that of the connections, whose reasons for refusing the window shows.
FOLDERS = [HERE.parent / "app", HERE.parent / "providers"]
# Of the agent, only what says why a service or a sign-in cannot be used.
FILES = [HERE.parent / "agent" / name for name in ("google.blood", "models.blood")]
sys.path.insert(0, str(ROOT / "scripts"))
import web_locales  # noqa: E402

LANGUAGES = ["zh", "zh-TW", "ja", "ko", "es", "fr", "de", "pt-BR", "ru", "it", "tr", "vi", "id", "pl", "uk"]


# Texts that the app puts together from the names of values.
MADE = ["Asked", "$1 B", "Minimal", "Low", "Medium", "High", "Extra high", "Max"]


def scan(code: str) -> list[str]:
    """The string literals, with $1, $2 and so on where a value goes, those of agent.joined and `+` as one."""
    out: list[str] = []
    i = 0
    joined: list[str] | None = None
    while i < len(code):
        if code.startswith("//", i):
            i = code.find("\n", i)
            if i < 0:
                break
        elif code.startswith('"""', i):
            i = code.index('"""', i + 3) + 3
        elif code[i] == "'":
            m = re.compile(r"'(\\.|[^'\\])'").match(code, i)
            i = m.end() if m else i + 1
        elif code[i] == '"':
            text, inner, i = literal(code, i)
            out += inner
            if joined is None:
                out.append(text)
            else:
                joined.append(text)
        elif code.startswith("agent.joined([", i):
            joined = []
            i += len("agent.joined([")
        elif joined is not None and code.startswith("])", i):
            out.append(renumbered(joined))
            joined = None
            i += 2
        else:
            i += 1
    return out


def renumbered(parts: list[str]) -> str:
    n = 0
    out = []
    for part in parts:
        most = max([int(x) for x in re.findall(r"\$(\d)", part)], default=0)
        out.append(re.sub(r"\$(\d)", lambda m, n=n: f"${int(m[1]) + n}", part))
        n += most
    return "".join(out)


def literal(code: str, i: int) -> tuple[str, list[str], int]:
    out, inner, n = [], [], 0
    i += 1
    while code[i] != '"':
        c = code[i]
        if c == "\\":
            if code.startswith("\\u{", i):
                end = code.index("}", i)
                out.append(chr(int(code[i + 3:end], 16)))
                i = end + 1
                continue
            out.append({"n": "\n", "t": "\t", "r": "\r"}.get(code[i + 1], code[i + 1]))
            i += 2
        elif code.startswith("$$", i):
            out.append("$")
            i += 2
        elif code.startswith("${", i):
            depth, i, start = 1, i + 2, i + 2
            while depth:
                if code[i] == '"':
                    i = literal(code, i)[2]
                    continue
                depth += {"{": 1, "}": -1}.get(code[i], 0)
                i += 1
            inner += scan(code[start:i - 1])
            n += 1
            out.append(f"${n}")
        elif c == "$" and (m := re.compile(r"\$[A-Za-z_]\w*").match(code, i)):
            n += 1
            out.append(f"${n}")
            i = m.end()
        else:
            out.append(c)
            i += 1
    return "".join(out), inner, i + 1


def texts() -> list[str]:
    found: dict[str, None] = dict.fromkeys(MADE)
    for path in [*(p for folder in FOLDERS for p in sorted(folder.glob("*.blood"))), *FILES]:
        if path.name.endswith(("_tests.blood", "_data.blood")) or path.name in ("prompt.blood", "asides.blood"):
            continue
        for text in scan(path.read_text(encoding="utf-8")):
            text = text.strip()
            words = re.sub(r"\$\d", "", text)
            if re.search(r"[A-Za-z]{2}", words) and len(re.findall(r"\$\d", text)) < 9:
                found[text] = None
    return list(found)


def catalogs() -> dict[str, dict[str, str]]:
    out = {}
    for name in LANGUAGES:
        path = web_locales.WEB / ("i18n.js" if name == "zh" else f"locale-{name}.js")
        ours = HERE / "own" / f"{name}.json"
        mine = {}
        for key, value in web_locales.catalog(path).items():
            mine[key.strip().replace("Freehand", "BloodyHands")] = value.strip().replace("Freehand", "BloodyHands")
        if ours.exists():
            mine |= json.loads(ours.read_text(encoding="utf-8"))
        out[name] = mine
    return out


def quoted(text: str) -> str:
    text = text.replace("\\", "\\\\").replace('"', '\\"').replace("\n", "\\n").replace("$", "$$")
    return f'"{text}"'


def lists() -> str:
    known = catalogs()
    keys = sorted((t for t in texts() if any(t in known[x] for x in LANGUAGES)), key=lambda t: t.encode())
    weight = {k: len(re.sub(r"\$\d", "", k)) for k in keys}
    filled = sorted((i for i, k in enumerate(keys) if re.search(r"\$\d", k)), key=lambda i: (-weight[keys[i]], i))
    out = ["/// Written by words/build.py from upstream's catalogs and words/own: change those, not this file.",
           "namespace words", "", f"const KEYS: [str; {len(keys)}] = ["]
    out += [f"    {quoted(k)}," for k in keys]
    out += ["]", "", "/// The keys with places in them, those with most words first.",
            f"const FILLED: [u64; {len(filled)}] = [{', '.join(map(str, filled))}]", ""]
    for name in LANGUAGES:
        out.append(f"const {name.upper().replace('-', '_')}: [str; {len(keys)}] = [")
        out += [f"    {quoted(known[name].get(k, ''))}," for k in keys]
        out += ["]", ""]
    out += ["priv fn said_at(language: u64, i: u64) -> str {", "    match language {"]
    for n, name in enumerate(LANGUAGES):
        out.append(f"        {n if n + 1 < len(LANGUAGES) else '_'} => {name.upper().replace('-', '_')}[i].clone(),")
    out += ["    }", "}", ""]
    return "\n".join(out)


def main() -> int:
    path = HERE / "lists.blood"
    what = sys.argv[1] if len(sys.argv) > 1 else ""
    if what == "missing":
        known = catalogs()[sys.argv[2]]
        # Commands, names of settings and the like are among them too: only a person can tell.
        gone = [t for t in texts() if t not in known and (" " in t or t[:1].isupper())]
        print(json.dumps(dict.fromkeys(gone, ""), ensure_ascii=False, indent=1))
        return 0
    new = lists()
    if what == "check":
        if path.read_text(encoding="utf-8") != new:
            print("words/lists.blood is out of date: run python words/build.py", file=sys.stderr)
            return 1
        return 0
    path.write_text(new, encoding="utf-8", newline="\n")
    print(f"{new.count(chr(10))} lines")
    return 0


if __name__ == "__main__":
    sys.exit(main())
