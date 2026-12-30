"""Writes model_data.blood from upstream's table of models. Run it from anywhere after that table changes.

A line is a value and the names that have it. Reasoning efforts are kept per service, whose line begins with @.
"""
import json
import textwrap
from pathlib import Path

HERE = Path(__file__).resolve().parent
UPSTREAM = HERE.parents[1] / "src/freehand/model-metadata.json"
# The services that upstream finds by one of these names (modelmetadata.HOST_PROVIDERS). Any other is found by its host.
NAMED = {"openai", "anthropic", "google", "xai", "groq", "mistral", "amazon-bedrock", "azure",
         "azure-cognitive-services", "google-vertex", "google-vertex-anthropic", "localhost"}


def lines(values):
    """{name: value} as one or more lines for each value."""
    groups = {}
    for name, value in values.items():
        assert not set(name) & set(' \\"'), name
        groups.setdefault(value, []).append(name.replace("$", "$$"))
    for value, names in groups.items():
        for part in textwrap.wrap(" ".join(names), 110 - len(value), break_long_words=False, break_on_hyphens=False):
            yield f"    {value} {part}"


def main():
    data = json.loads(UPSTREAM.read_text("utf-8"))
    windows = {name: str(m["context_window"]) for name, m in data["models"].items() if m.get("context_window")}
    efforts = []
    for service, models in data["efforts"].items():
        if service in NAMED or ("." in service and "$" not in service):    # the others are not hosts
            efforts += [f"    @{service}", *lines({n: v.replace(" ", ",") or "-" for n, v in models.items()})]
    out = ["/// What is known about models: written by agent/model_data.py from upstream's model-metadata.json. Change that "
           "script,", "/// not this file.", "namespace agent", "", "const MODEL_WINDOWS: str = \"\"\"", *lines(windows),
           '    """', "", 'const MODEL_EFFORTS: str = """', *efforts, '    """', ""]
    (HERE / "model_data.blood").write_text("\n".join(out), "utf-8", newline="\n")


if __name__ == "__main__":
    main()
