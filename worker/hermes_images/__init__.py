"""Flickr image selection for VALORANT quote cards.

    from hermes_images import ImageFinder, load_data

    roster, stars = load_data()
    finder = ImageFinder(api_key="...", roster=roster, stars=stars,
                         workdir="hermes-images-data")

    result = finder.for_quote("FNS", about_team="Paper Rex")
    for path in result.paths:
        ...            # two 5:7 JPEGs: one FNS, one Paper Rex
    for warning in result.warnings:
        log(warning)   # group shots, thin pools, unrostered speakers
"""

from __future__ import annotations

import json
import os
from pathlib import Path

from .finder import IMAGES_PER_CARD, Image, ImageFinder, Result

__all__ = ["ImageFinder", "Image", "Result", "load_data", "IMAGES_PER_CARD",
           "DEFAULT_API_KEY"]

# Public Flickr search needs only the read-only app key. Keep it in the
# deployment environment so clean source archives and Docker layers carry no
# credential material.
DEFAULT_API_KEY = os.environ.get("FLICKR_API_KEY", "")


def load_data(directory: str | Path | None = None) -> tuple[dict, dict]:
    """Load the bundled roster.json and stars.json."""
    base = Path(directory) if directory else Path(__file__).parent / "assets"
    roster = json.loads((base / "roster.json").read_text(encoding="utf-8"))
    stars = json.loads((base / "stars.json").read_text(encoding="utf-8"))
    return roster, stars
