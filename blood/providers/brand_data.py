"""Writes brand_data.blood from upstream's model-icons.json. Run it from anywhere after that file changes.

A line of a table is a value and the names that have it. The icons are SVG, each after a line with @ and its name.
"""
import json
import re
import textwrap
from pathlib import Path

HERE = Path(__file__).resolve().parent
UPSTREAM = HERE.parents[1] / "src/freehand/model-icons.json"


def wrapped(text, width):
    return textwrap.wrap(text, width, break_long_words=False, break_on_hyphens=False)


def lines(values):
    """{name: value} as one or more lines for each value."""
    groups = {}
    for name, value in values.items():
        assert name and value and not set(name + value) & set(' \\"$@'), (name, value)
        groups.setdefault(value, []).append(name)
    for value, names in groups.items():
        for part in wrapped(" ".join(names), 114 - len(value)):
            yield f"    {value} {part}"


def plainer(name, svg):
    """Blood's svg package has no masks and no radial gradients. Two icons are nothing without them."""
    if name == "nova-color":
        # The star is a mask over a square with the colours: the star itself takes them.
        star = max(re.findall(r'<path d="([^"]*)" fill="#fff">', svg), key=len)
        paint = re.search(r'fill="(url[^"]*)"', svg).group(1)
        defs = svg[svg.index("<defs>"):]
        svg = f'<svg viewBox="0 0 24 24" xmlns="http://www.w3.org/2000/svg"><path d="{star}" fill="{paint}"></path>{defs}'
    if name == "kling-color":
        # From the centre of each radial gradient to its edge, across the shape that it fills.
        for ends in ('x1="5.2" y1="13.6" x2="12.4" y2="0.6"', 'x1="18.8" y1="10.4" x2="11.6" y2="23.4"'):
            svg, n = re.subn(r'<radialGradient cx="0" cy="0" gradientTransform="[^"]*"(.*?) r="1">',
                             rf"<linearGradient {ends}\1>", svg, count=1)
            assert n == 1
        svg = svg.replace("</radialGradient>", "</linearGradient>")
    assert name == "poolside-color" or not re.search("<mask|<radial", svg), name
    return svg


def main():
    data = json.loads(UPSTREAM.read_text("utf-8"))
    out = ["/// Which icon a model's name gets: written by providers/brand_data.py from upstream's model-icons.json. Change that",
           "/// script, not this file. The index comes from models.dev and the icons from LobeHub's icon set.",
           "namespace providers"]
    for table in ("models", "families", "family_of"):
        out += ["", f'const BRAND_{table.upper()}: str = """', *lines(data[table]), '    """']
    out += ["", 'const BRAND_HEADS: str = """', *("    " + x for x in wrapped(" ".join(data["heads"]), 115)), '    """']
    out += ["", 'const BRAND_ICONS: str = """']
    assert sorted(data["svg"]) == data["icons"]
    for name, svg in sorted(data["svg"].items()):
        svg = plainer(name, svg)
        assert '"""' not in svg and "$" not in svg and "\\" not in svg and "@" not in svg, name
        out += [f"    @{name}", *("    " + x for x in wrapped(svg, 115))]
    out += ['    """', ""]
    (HERE / "brand_data.blood").write_text("\n".join(out), "utf-8", newline="\n")


if __name__ == "__main__":
    main()
