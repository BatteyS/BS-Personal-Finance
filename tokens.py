"""The SB design system's tokens, the one place the page's colors, fonts and sizes come from.

assets/tokens.css is a generated file; never edit it here.
The page's style rules use its variables (css), Python draws the icon in its dark colors (rgb),
and .streamlit/config.toml holds the same values for Streamlit's theme (tests/test_look.py checks
they agree).
"""

from __future__ import annotations

import re
from pathlib import Path

SOURCE = Path(__file__).resolve().parent / "assets" / "tokens.css"
# The dark block (:root, the default) and the light one; the "auto" copy of light is left out.
BLOCK = re.compile(r':root(\[data-theme="light"\])?\s*\{(.*?)\}', re.S)
VARIABLE = re.compile(r"--([\w-]+):\s*([^;]+);")


def read(path: Path = SOURCE) -> dict[str, dict[str, str]]:
    """{"dark": {name: value}, "light": {name: value}} from a tokens.css; light holds the colors only."""
    modes: dict[str, dict[str, str]] = {"dark": {}, "light": {}}
    for light, body in BLOCK.findall(path.read_text(encoding="utf-8")):
        modes["light" if light else "dark"].update(VARIABLE.findall(body))
    return modes


def css(path: Path = SOURCE) -> str:
    """A :root rule with every token as a CSS variable. A color that differs between the modes is
    light-dark(light, dark), so it follows the theme Streamlit shows (which sets color-scheme), not
    tokens.css's data-theme attribute, which Streamlit never sets."""
    modes = read(path)
    lines = [f"--{name}: light-dark({modes['light'][name]}, {value});" if modes["light"].get(name, value) != value
             else f"--{name}: {value};" for name, value in modes["dark"].items()]
    return ":root {" + " ".join(lines) + "}"


def rgb(name: str, mode: str = "dark") -> tuple[int, int, int]:
    """A color token as (red, green, blue), for drawing in Python: rgb("accent") is (242, 193, 78)."""
    value = read()[mode][name].lstrip("#")
    return int(value[0:2], 16), int(value[2:4], 16), int(value[4:6], 16)
