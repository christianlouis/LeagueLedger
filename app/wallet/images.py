"""Pass images from the existing emblem (app/static/images/logos/emblem.png).

* ``icon.png`` (lock screen, notifications): the emblem on its cream paper,
  cropped to the seal, 29/58/87 px.
* ``logo.png`` (top left of the pass): the emblem's ink in the pass's cream
  foreground colour on a transparent background, so it reads on the dark
  green pass, 50/100/150 px.
Generated once per process with Pillow and cached.
"""
from __future__ import annotations

import io
from functools import lru_cache
from pathlib import Path
from typing import Dict

from PIL import Image, ImageOps

from .service import FOREGROUND_RGB

EMBLEM = Path(__file__).resolve().parents[1] / "static" / "images" / "logos" / "emblem.png"
ICON_SIZES = {"icon.png": 29, "icon@2x.png": 58, "icon@3x.png": 87}
LOGO_SIZES = {"logo.png": 50, "logo@2x.png": 100, "logo@3x.png": 150}


def _png(image: Image.Image) -> bytes:
    buffer = io.BytesIO()
    image.save(buffer, format="PNG", optimize=True)
    return buffer.getvalue()


def _seal() -> tuple:
    """The emblem cropped square to its ink, plus the ink mask (255 = ink)."""
    source = Image.open(EMBLEM).convert("RGB")
    ink = ImageOps.invert(source.convert("L")).point(lambda value: 255 if value > 90 else 0)
    left, top, right, bottom = ink.getbbox() or (0, 0, *source.size)
    side = max(right - left, bottom - top) + 16
    cx, cy = (left + right) // 2, (top + bottom) // 2
    box = (cx - side // 2, cy - side // 2, cx - side // 2 + side, cy - side // 2 + side)
    darkness = ImageOps.invert(source.convert("L")).point(lambda value: min(255, max(0, (value - 25) * 2)))
    return source.crop(box), darkness.crop(box)


@lru_cache(maxsize=1)
def pass_images() -> Dict[str, bytes]:
    seal, mask = _seal()
    images: Dict[str, bytes] = {}
    for name, size in ICON_SIZES.items():
        images[name] = _png(seal.resize((size, size), Image.LANCZOS))
    for name, size in LOGO_SIZES.items():
        logo = Image.new("RGBA", (size, size), (*FOREGROUND_RGB, 0))
        logo.putalpha(mask.resize((size, size), Image.LANCZOS))
        images[name] = _png(logo)
    return images


def google_logo_png() -> bytes:
    """Round logo for Google Wallet (served at /wallet/logo.png)."""
    return pass_images()["icon@3x.png"]
