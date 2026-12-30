"""Writes ../logo_data.blood from the pictures in this folder. Blood 0.0.26 cannot embed a file in a program.

Run it after changing a picture: python3 app/logo/embed.py (needs Pillow).
"""
import base64
import io
import pathlib

from PIL import Image

HERE = pathlib.Path(__file__).parent
out = ['/// The logo\'s pictures, as PNG files in base64. Written by logo/embed.py: change the pictures, not this file.',
       'namespace bloodyhands', '']
for name in ("small-dark", "small-light", "large-dark", "large-light", "tile"):
    picture = Image.open(HERE / f"{name}.png").convert("RGBA").quantize(256, Image.Quantize.FASTOCTREE)
    data = io.BytesIO()
    picture.save(data, "PNG", optimize=True)
    text = base64.b64encode(data.getvalue()).decode()
    out.append(f'const {name.replace("-", "_").upper()}_PNG: str = """')
    out += ["    " + text[i:i + 112] for i in range(0, len(text), 112)]
    out += ['"""', '']
(HERE.parent / "logo_data.blood").write_text("\n".join(out))
