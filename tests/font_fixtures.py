"""
Tiny two-axis TrueType fonts for tests that need a real `fvar` but no Source Han glyph data.
"""

from pathlib import Path

from fontTools.fontBuilder import FontBuilder
from fontTools.pens.ttGlyphPen import TTGlyphPen
from fontTools.ttLib import newTable

from scripts.config import FONT_VERSION, REGIONS, STYLES


def write_tiny_vf(
    path: Path,
    advance: int = 500,
    modified: int = 3_000_000_000,
    region_key: str = "jp",
    style_key: str = "sans",
) -> Path:
    """Write a 2-glyph font with `wght` 250-900 and `wdth` 70-100 axes to `path`."""
    pen = TTGlyphPen(None)
    pen.moveTo((0, 0))
    pen.lineTo((0, 700))
    pen.lineTo((400, 700))
    pen.closePath()
    triangle = pen.glyph()

    fb = FontBuilder(unitsPerEm=1000, isTTF=True)
    fb.setupGlyphOrder([".notdef", "a"])
    fb.setupCharacterMap({0x61: "a"})
    fb.setupGlyf({".notdef": TTGlyphPen(None).glyph(), "a": triangle})
    fb.setupHorizontalMetrics({".notdef": (advance, 0), "a": (advance, 0)})
    fb.setupHorizontalHeader(ascent=880, descent=-120)
    fb.setupNameTable({"familyName": "Tiny", "styleName": "Regular"})
    _, family_ps, _ = STYLES[style_key].family_names(REGIONS[region_key])
    fb.font["name"].setName(f"{FONT_VERSION};{family_ps}-VF", 3, 3, 1, 0x0409)
    fb.setupOS2()
    fb.setupPost()
    fb.setupFvar(
        axes=[("wght", 250, 400, 900, "Weight"), ("wdth", 70, 100, 100, "Width")],
        instances=[],
    )
    gvar = newTable("gvar")
    gvar.variations = {".notdef": [], "a": []}
    fb.font["gvar"] = gvar
    fb.font["head"].fontRevision = float(FONT_VERSION)
    fb.font["head"].created = 3_000_000_000
    fb.font["head"].modified = modified
    fb.save(str(path))
    return path
