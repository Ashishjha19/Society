"""
Registers a bundled Unicode TTF font with reportlab so generated PDFs can
render the Indian Rupee sign (₹) and other non-ASCII characters correctly.
ReportLab's built-in base-14 fonts (Helvetica, Times, etc.) do NOT include
a ₹ glyph — without this, every amount on a bill/letter renders as a
"tofu" box instead of the currency symbol. The font files are bundled in
the repo (app/static/fonts/) rather than relying on system fonts, so this
works identically on any deployment target (Render, local Windows, etc.)
regardless of what fonts happen to be installed on that machine.
"""
import os
from reportlab.pdfbase import pdfmetrics
from reportlab.pdfbase.ttfonts import TTFont

_FONTS_DIR = os.path.join(os.path.dirname(__file__), "static", "fonts")

FONT_REGULAR = "DejaVuSans"
FONT_BOLD = "DejaVuSans-Bold"

_registered = False


def ensure_fonts_registered():
    global _registered
    if _registered:
        return
    pdfmetrics.registerFont(TTFont(FONT_REGULAR, os.path.join(_FONTS_DIR, "DejaVuSans.ttf")))
    pdfmetrics.registerFont(TTFont(FONT_BOLD, os.path.join(_FONTS_DIR, "DejaVuSans-Bold.ttf")))
    _registered = True
