"""Per-journal accent palettes."""

from __future__ import annotations

import pytest

from services.theme import PALETTES, palette_for, theme_css


def _luminance(hex_colour: str) -> float:
    channels = [int(hex_colour[i : i + 2], 16) / 255 for i in (1, 3, 5)]
    lin = [c / 12.92 if c <= 0.03928 else ((c + 0.055) / 1.055) ** 2.4 for c in channels]
    return 0.2126 * lin[0] + 0.7152 * lin[1] + 0.0722 * lin[2]


def _contrast(a: str, b: str) -> float:
    hi, lo = sorted((_luminance(a), _luminance(b)), reverse=True)
    return (hi + 0.05) / (lo + 0.05)


def test_journal_palettes_are_green_and_purple_and_case_insensitive():
    green = palette_for("elkolind").accent
    purple = palette_for("JASENS").accent
    red, g, b = (int(green[i : i + 2], 16) for i in (1, 3, 5))
    assert g > red and g > b  # green hue
    red, g, b = (int(purple[i : i + 2], 16) for i in (1, 3, 5))
    assert b > g and red > g  # purple hue
    assert purple == "#6D3FD0"


@pytest.mark.parametrize("value", ["XYZ", "", None])
def test_unknown_journal_falls_back_to_default_blue(value):
    assert palette_for(value) == PALETTES["DEFAULT"]
    assert PALETTES["DEFAULT"].accent == "#2F6FED"


def test_theme_css_exposes_accent_variables():
    css = theme_css("JASENS")
    assert "--jas-accent:#6D3FD0" in css and "--jas-accent-soft:" in css and "--jas-accent-text:" in css
    assert css.startswith("<style>") and css.endswith("</style>")


@pytest.mark.parametrize("name", sorted(PALETTES))
def test_palettes_meet_text_contrast(name):
    p = PALETTES[name]
    assert _contrast("#FFFFFF", p.accent) >= 4.5  # white text on accent buttons
    assert _contrast(p.accent_text, p.accent_soft) >= 4.5  # chip text on soft background
