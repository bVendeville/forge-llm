"""
Deck sets ("rotations") for the evaluation harness.

Each rotation is a list of preconstructed decks that Forge ships in
``forge-gui/res/quest/precons/`` and that were released together, so they were
designed to be played against each other. See docs/EVAL_DECKS.md for why these
sets were chosen.
"""

from pathlib import Path
from typing import Dict, List

PRECON_DIR = Path(__file__).resolve().parent.parent.parent / "forge-gui" / "res" / "quest" / "precons"

ROTATIONS: Dict[str, List[str]] = {
    # Core Set 2019 Welcome Decks: 10 simple two-colour decks. Pilot / smoke-test pool.
    "m19-welcome": [f"Core Set 2019 Welcome Deck {c}" for c in
                    ("WU", "UB", "BR", "RG", "GW", "WB", "UR", "BG", "RW", "GU")],
    # Magic 2014 intro packs.
    "m14": ["Bestial Strength", "Death Reaper", "Fire Surge", "Lightforce", "Psychic Labyrinth"],
    # Khans of Tarkir intro packs (5 clans + the Mardu-coloured "Conquering Hordes").
    "ktk": ["Abzan Siege", "Conquering Hordes", "Jeskai Monks", "Mardu Raiders",
            "Sultai Schemers", "Temur Avalanche"],
    # Return to Ravnica + Gatecrash guild intro packs (10 guilds, one block).
    "rtr-gtc": ["Azorius Advance", "Golgari Growth", "Izzet Ingenuity", "Rakdos Raid",
                "Selesnya Surge", "Boros Battalion", "Dimir Dementia", "Gruul Goliaths",
                "Orzhov Oppression", "Simic Synthesis"],
}


def deck_path(name: str) -> Path:
    """Path of a precon by its file name (without ``.dck``)."""
    p = PRECON_DIR / f"{name}.dck"
    if not p.is_file():
        raise FileNotFoundError(p)
    return p
