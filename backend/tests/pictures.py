"""Pictures with known text, made with Pillow, for the tests of M7.5."""

from __future__ import annotations

import io
import os
from pathlib import Path

from PIL import Image, ImageDraw, ImageFilter, ImageFont

LINES = (
    "Procès-verbal de la réunion",
    "Facture 88213 à régler avant février",
    "The invoice needs four approvals",
)
WORDS = {word for line in LINES for word in line.split()}


def picture(
    size: tuple[int, int] = (1000, 300),
    lines: tuple[str, ...] = LINES,
    places: tuple[tuple[int, int], ...] = (),
    ink: str = "black",
    paper: str = "white",
) -> Image.Image:
    image = Image.new("RGB", size, paper)
    draw = ImageDraw.Draw(image)
    fonts = Path(os.environ.get("SYSTEMROOT", r"C:\Windows")) / "Fonts"
    font = ImageFont.truetype(str(fonts / "segoeui.ttf"), 32)
    for n, line in enumerate(lines):
        draw.text(places[n] if places else (40, 40 + 60 * n), line, font=font, fill=ink)
    return image


def saved(image: Image.Image, kind: str = "PNG", *others: Image.Image) -> bytes:
    """``others``: further pages of a TIFF or PDF."""
    data = io.BytesIO()
    if others:
        image.save(data, kind, save_all=True, append_images=list(others))
    else:
        image.save(data, kind)
    return data.getvalue()


def scan(*lines: str) -> Image.Image:
    """A page as from a scanner: a little turned, grey and not sharp."""
    page = picture((1240, 600), lines)
    page = page.rotate(0.7, fillcolor="white", resample=Image.Resampling.BICUBIC)
    return page.filter(ImageFilter.GaussianBlur(0.8)).convert("L")


def turned(image: Image.Image) -> bytes:
    """As phones store it: lying down, with a note on how to turn it."""
    exif = Image.Exif()
    exif[274] = 6
    data = io.BytesIO()
    image.transpose(Image.Transpose.ROTATE_90).save(data, "JPEG", exif=exif, quality=90)
    return data.getvalue()
