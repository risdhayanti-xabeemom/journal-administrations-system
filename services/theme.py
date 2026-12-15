"""Per-journal accent colours, emitted as CSS variables."""

from __future__ import annotations

from dataclasses import dataclass


@dataclass(frozen=True)
class Palette:
    accent: str       # buttons, active tabs, links (white text on top must read at >= 4.5:1)
    accent_soft: str  # chip / highlight background
    accent_text: str  # text on accent_soft


PALETTES: dict[str, Palette] = {
    "ELKOLIND": Palette("#15803D", "#D7F3E0", "#0F5F2E"),
    "JASENS": Palette("#6D3FD0", "#E6DAFB", "#3B1E8C"),
    "DEFAULT": Palette("#2F6FED", "#DCE8FF", "#1B4DB8"),
}


def palette_for(abbreviation: str | None) -> Palette:
    return PALETTES.get((abbreviation or "").strip().upper(), PALETTES["DEFAULT"])


def theme_css(abbreviation: str | None) -> str:
    p = palette_for(abbreviation)
    return (
        "<style>:root{"
        f"--jas-accent:{p.accent};--jas-accent-soft:{p.accent_soft};--jas-accent-text:{p.accent_text};"
        "}</style>"
    )
