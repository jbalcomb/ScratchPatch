"""Product barcode numbers (UPC-A, EAN-13, EAN-8): read from the barcode itself when it decodes, else from the
digits the model reads under it, and kept only when the check digit is right, so a misread number is dropped
instead of stored.

Two numbers for the same product compare equal through ``gtin`` (a 12-digit UPC-A is a 13-digit EAN-13 with a
leading 0). The barcode decoder is zbar (``pyzbar``, with ``libzbar0`` in the Docker image); without it, only the
model's digits are used.
"""
from __future__ import annotations

import re
from pathlib import Path

LENGTHS = (8, 12, 13)


def check_digit_ok(code: str) -> bool:
    """The GS1 check: digits weighted 3 and 1 from the right (the check digit itself weighs 1)."""
    if not code.isdigit() or len(code) not in LENGTHS:
        return False
    total = sum(int(d) * (3 if i % 2 else 1) for i, d in enumerate(reversed(code)))
    return total % 10 == 0


def clean(value) -> str | None:
    """A barcode number as read ("0 12345 67890 5", "012345678905") -> its digits if they make a valid code."""
    digits = re.sub(r"[\s-]", "", str(value or ""))
    return digits if check_digit_ok(digits) else None


def gtin(code: str | None) -> str | None:
    """For comparing: the code padded to 14 digits (UPC-A 012345678905 and EAN-13 0012345678905 agree)."""
    return code.zfill(14) if code else None


def decode(paths: list[Path]) -> str | None:
    """The first valid product barcode found in the photos, or None (also when zbar isn't installed)."""
    try:
        from PIL import Image, ImageOps
        from pyzbar import pyzbar
    except Exception:  # noqa: BLE001 - pyzbar or its libzbar missing: the model's digits are used instead
        return None
    for path in paths:
        try:
            with Image.open(path) as im:
                im = ImageOps.exif_transpose(im).convert("L")
                if max(im.size) > 2400:
                    im.thumbnail((2400, 2400))
                for found in pyzbar.decode(im, symbols=[pyzbar.ZBarSymbol.EAN13, pyzbar.ZBarSymbol.UPCA,
                                                        pyzbar.ZBarSymbol.EAN8]):
                    code = clean(found.data.decode("ascii", "replace"))
                    if code:
                        return code
        except Exception:  # noqa: BLE001 - a photo that won't open: try the next
            continue
    return None
