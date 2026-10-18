#!/usr/bin/env python3
"""
Visual preview and upstream diff PNG generator for GenSou Font.

Provides two subcommands using only `fontTools`, `numpy`, and standard library `zlib`:
1. `glyph`: Render a 3-panel comparison PNG (left: upstream Source Han VF at `wght`,
   middle: built GenSou VF at `wght` x `wdth`, right: pixel diff overlay with red =
   upstream-only and blue = output-only).
2. `line`: Render a multi-row specimen PNG comparing a text string across multiple
   `(wdth, wght)` presets.

Usage:
  uv run python scripts/preview.py glyph --style sans --char 弣 --wght 900 --wdth 100 -o diff.png
  uv run python scripts/preview.py line --style sans --text "機械翻訳の品質" -o line.png
"""

import argparse
from pathlib import Path
import struct
import sys
import tempfile
import zlib
import numpy as np
from fontTools.pens.basePen import BasePen
from fontTools.ttLib import TTFont

sys.path.insert(0, str(Path(__file__).resolve().parent))
from config import (
    REGIONS,
    STYLES,
    VF_MASTER_WEIGHTS,
    VF_MASTER_WIDTHS,
    ensure_supported_region,
)


class FlattenPen(BasePen):
    """Flatten TrueType quadratic and PostScript cubic curves into polyline contours."""

    def __init__(self, glyph_set, cubic_steps: int = 16, quad_steps: int = 12):
        super().__init__(glyph_set)
        self.contours: list[list[tuple[float, float]]] = []
        self.cur: list[tuple[float, float]] = []
        self._cubic_t = np.linspace(0.0, 1.0, cubic_steps + 1)[1:]
        self._quad_t = np.linspace(0.0, 1.0, quad_steps + 1)[1:]

    def _moveTo(self, p: tuple[float, float]) -> None:
        self.cur = [(float(p[0]), float(p[1]))]

    def _lineTo(self, p: tuple[float, float]) -> None:
        self.cur.append((float(p[0]), float(p[1])))

    def _curveToOne(
        self,
        a: tuple[float, float],
        b: tuple[float, float],
        c: tuple[float, float],
    ) -> None:
        p0 = np.array(self.cur[-1], dtype=np.float64)
        pa = np.array(a, dtype=np.float64)
        pb = np.array(b, dtype=np.float64)
        pc = np.array(c, dtype=np.float64)
        t = self._cubic_t[:, None]
        u = 1.0 - t
        pts = (u**3) * p0 + 3.0 * (u**2) * t * pa + 3.0 * u * (t**2) * pb + (t**3) * pc
        for pt in pts:
            self.cur.append((float(pt[0]), float(pt[1])))

    def _qCurveToOne(
        self,
        a: tuple[float, float],
        b: tuple[float, float],
    ) -> None:
        p0 = np.array(self.cur[-1], dtype=np.float64)
        pa = np.array(a, dtype=np.float64)
        pb = np.array(b, dtype=np.float64)
        t = self._quad_t[:, None]
        u = 1.0 - t
        pts = (u**2) * p0 + 2.0 * u * t * pa + (t**2) * pb
        for pt in pts:
            self.cur.append((float(pt[0]), float(pt[1])))

    def _closePath(self) -> None:
        if self.cur:
            self.contours.append(self.cur)
        self.cur = []

    _endPath = _closePath


def rasterize_contours(
    contours: list[list[tuple[float, float]]],
    width_px: int,
    height_px: int,
    x0: float,
    y_top: float,
    scale: float,
) -> np.ndarray:
    """
    Rasterize flattened contours onto a boolean `(height_px, width_px)` mask
    using the non-zero winding rule. `scale` is pixels per UPM unit.
    """
    xs = x0 + (np.arange(width_px, dtype=np.float64) + 0.5) / scale
    ys = y_top - (np.arange(height_px, dtype=np.float64) + 0.5) / scale
    wind = np.zeros((height_px, width_px), dtype=np.int32)

    for c in contours:
        if len(c) < 2:
            continue
        pts = np.array(c + [c[0]], dtype=np.float64)
        for (xa, ya), (xb, yb) in zip(pts[:-1], pts[1:]):
            if ya == yb:
                continue
            up = ya < yb
            lo, hi = (ya, yb) if up else (yb, ya)
            row_indices = np.flatnonzero((ys >= lo) & (ys < hi))
            if row_indices.size == 0:
                continue
            y_sub = ys[row_indices][:, None]
            xc = xa + (y_sub - ya) * (xb - xa) / (yb - ya)
            delta = 1 if up else -1
            wind[row_indices] += np.where(xs[None, :] < xc, delta, 0)

    return wind != 0


def write_png_atomic(path: Path, rgb: np.ndarray) -> None:
    """Write an `(H, W, 3)` uint8 RGB array to `path` atomically as a PNG image."""
    if rgb.ndim != 3 or rgb.shape[2] != 3:
        raise ValueError(f"Expected (H, W, 3) RGB array, got shape {rgb.shape}")
    h, w, _ = rgb.shape
    rgb_u8 = np.ascontiguousarray(rgb, dtype=np.uint8)
    raw = b"".join(b"\x00" + rgb_u8[i].tobytes() for i in range(h))

    def make_chunk(tag: bytes, data: bytes) -> bytes:
        crc = zlib.crc32(tag + data) & 0xFFFFFFFF
        return struct.pack(">I", len(data)) + tag + data + struct.pack(">I", crc)

    ihdr = struct.pack(">IIBBBBB", w, h, 8, 2, 0, 0, 0)
    png_bytes = (
        b"\x89PNG\r\n\x1a\n"
        + make_chunk(b"IHDR", ihdr)
        + make_chunk(b"IDAT", zlib.compress(raw, level=9))
        + make_chunk(b"IEND", b"")
    )

    path.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.NamedTemporaryFile(
        dir=path.parent, prefix=f".{path.name}.", suffix=".tmp", delete=False
    ) as tmp_f:
        tmp_path = Path(tmp_f.name)
        tmp_f.write(png_bytes)
    tmp_path.replace(path)


def parse_codepoint(spec: str) -> int:
    """
    Parse a single character ('弣') or hexadecimal codepoint ('5f23', '0x5f23', 'U+5F23').
    """
    s = spec.strip()
    if not s:
        raise ValueError("Character/codepoint specification must not be empty")
    upper = s.upper()
    if upper.startswith("U+") or upper.startswith("0X"):
        return int(s[2:], 16)
    if len(s) == 1 and not all(c in "0123456789abcdefABCDEF" for c in s):
        return ord(s)
    if len(s) == 1:
        return ord(s)
    try:
        return int(s, 16)
    except ValueError as exc:
        raise ValueError(
            f"Invalid character or hex codepoint '{spec}': pass a single character or hex codepoint like U+5F23"
        ) from exc


def validate_axes(wdth: float, wght: float) -> None:
    min_wdth, max_wdth = min(VF_MASTER_WIDTHS), max(VF_MASTER_WIDTHS)
    min_wght, max_wght = min(VF_MASTER_WEIGHTS), max(VF_MASTER_WEIGHTS)
    if not (min_wdth <= wdth <= max_wdth):
        raise ValueError(
            f"wdth={wdth} is outside supported range [{min_wdth}, {max_wdth}]"
        )
    if not (min_wght <= wght <= max_wght):
        raise ValueError(
            f"wght={wght} is outside supported range [{min_wght}, {max_wght}]"
        )


def parse_presets(spec: str) -> list[tuple[float, float]]:
    """Parse comma-separated `wdth:wght` pairs such as `100:900,75:900,70:900,70:700`."""
    presets: list[tuple[float, float]] = []
    for item in spec.split(","):
        part = item.strip()
        if not part:
            continue
        if ":" not in part:
            raise ValueError(
                f"Invalid preset '{part}': expected 'wdth:wght' (e.g. '70:900')"
            )
        wdth_s, wght_s = part.split(":", 1)
        wdth = float(wdth_s)
        wght = float(wght_s)
        validate_axes(wdth, wght)
        presets.append((wdth, wght))
    if not presets:
        raise ValueError("At least one 'wdth:wght' preset is required")
    return presets


def render_glyph_diff(
    region_key: str,
    style_key: str,
    cp: int,
    wght: float,
    wdth: float,
    size: int,
    out_path: Path,
    sources_dir: Path,
    dist_dir: Path,
) -> tuple[int, int]:
    validate_axes(wdth, wght)
    if size < 32:
        raise ValueError(f"Canvas size must be >= 32 px, got {size}")

    region = REGIONS[region_key]
    ensure_supported_region(region)
    style = STYLES[style_key]
    _, family_ps, _ = style.family_names(region)

    src_path = style.source_path(sources_dir, region)
    vf_path = dist_dir / region.key / "variable" / f"{family_ps}-VF.ttf"
    if not src_path.exists():
        raise FileNotFoundError(f"Missing upstream source font: {src_path}")
    if not vf_path.exists():
        raise FileNotFoundError(f"Missing built Variable Font: {vf_path}")

    with TTFont(src_path) as u_font, TTFont(vf_path) as o_font:
        u_cmap = u_font.getBestCmap()
        o_cmap = o_font.getBestCmap()
        if cp not in o_cmap:
            raise ValueError(
                f"Codepoint U+{cp:04X} ({chr(cp)}) is not mapped in {vf_path.name}"
            )
        o_gname = o_cmap[cp]
        u_gname = u_cmap.get(cp, o_gname)

        u_gs = u_font.getGlyphSet(location={"wght": float(wght)}, normalized=False)
        o_gs = o_font.getGlyphSet(
            location={"wght": float(wght), "wdth": float(wdth)}, normalized=False
        )
        if u_gname not in u_gs:
            raise ValueError(
                f"Glyph '{u_gname}' for U+{cp:04X} not found in upstream {src_path.name}"
            )

        u_pen = FlattenPen(u_gs)
        u_gs[u_gname].draw(u_pen)
        o_pen = FlattenPen(o_gs)
        o_gs[o_gname].draw(o_pen)

    span = 1300.0
    scale = size / span
    mask_u = rasterize_contours(u_pen.contours, size, size, -150.0, 1100.0, scale)
    mask_o = rasterize_contours(o_pen.contours, size, size, -150.0, 1100.0, scale)

    white = np.full((size, size, 3), 255, dtype=np.uint8)
    panel_u = white.copy()
    panel_u[mask_u] = 0
    panel_o = white.copy()
    panel_o[mask_o] = 0

    panel_diff = white.copy()
    panel_diff[mask_u & mask_o] = 180
    panel_diff[mask_u & ~mask_o] = [220, 0, 0]
    panel_diff[~mask_u & mask_o] = [0, 0, 220]

    sep = np.full((size, 6, 3), 128, dtype=np.uint8)
    combined = np.concatenate([panel_u, sep, panel_o, sep, panel_diff], axis=1)
    write_png_atomic(out_path, combined)

    upstream_only = int((mask_u & ~mask_o).sum())
    output_only = int((~mask_u & mask_o).sum())
    return upstream_only, output_only


def render_line_specimen(
    region_key: str,
    style_key: str,
    text: str,
    presets: list[tuple[float, float]],
    scale: float,
    out_path: Path,
    dist_dir: Path,
) -> None:
    if not text:
        raise ValueError("Specimen text must not be empty")
    if scale <= 0.0:
        raise ValueError(f"Scale must be > 0, got {scale}")

    region = REGIONS[region_key]
    ensure_supported_region(region)
    style = STYLES[style_key]
    _, family_ps, _ = style.family_names(region)

    vf_path = dist_dir / region.key / "variable" / f"{family_ps}-VF.ttf"
    if not vf_path.exists():
        raise FileNotFoundError(f"Missing built Variable Font: {vf_path}")

    row_height = max(1, int(round(1100.0 * scale)))
    width_px = max(16, int(round(len(text) * 1000.0 * scale)) + 10)
    rows: list[np.ndarray] = []

    with TTFont(vf_path) as o_font:
        cmap = o_font.getBestCmap()
        for ch in text:
            if ord(ch) not in cmap:
                raise ValueError(
                    f"Character '{ch}' (U+{ord(ch):04X}) is not mapped in {vf_path.name}"
                )

        for idx, (wdth, wght) in enumerate(presets):
            gs = o_font.getGlyphSet(
                location={"wght": float(wght), "wdth": float(wdth)}, normalized=False
            )
            x_cursor = 0.0
            line_contours: list[list[tuple[float, float]]] = []
            for ch in text:
                gname = cmap[ord(ch)]
                pen = FlattenPen(gs)
                gs[gname].draw(pen)
                for contour in pen.contours:
                    line_contours.append([(px + x_cursor, py) for px, py in contour])
                x_cursor += gs[gname].width

            mask = rasterize_contours(
                line_contours, width_px, row_height, 0.0, 900.0, scale
            )
            img = np.full((row_height, width_px, 3), 255, dtype=np.uint8)
            img[mask] = 0
            rows.append(img)
            if idx + 1 < len(presets):
                rows.append(np.full((6, width_px, 3), 200, dtype=np.uint8))

    write_png_atomic(out_path, np.concatenate(rows, axis=0))


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="Render glyph comparison or multi-row line specimen PNGs for GenSou Font.",
        suggest_on_error=True,
    )
    subparsers = parser.add_subparsers(dest="command", required=True)

    glyph_p = subparsers.add_parser(
        "glyph",
        help="Render a 3-panel upstream vs output diff PNG for a single glyph",
        suggest_on_error=True,
    )
    glyph_p.add_argument(
        "--region",
        choices=list(REGIONS.keys()),
        default="jp",
        help="Target region key (default: jp)",
    )
    glyph_p.add_argument(
        "--style",
        choices=list(STYLES.keys()),
        default="sans",
        help="Target style: sans or serif (default: sans)",
    )
    glyph_p.add_argument(
        "--char",
        required=True,
        help="Single character (e.g. '弣') or hex codepoint (e.g. '5f23', 'U+5F23')",
    )
    glyph_p.add_argument(
        "--wght",
        type=float,
        default=900.0,
        help="Weight axis value in [250, 900] (default: 900)",
    )
    glyph_p.add_argument(
        "--wdth",
        type=float,
        default=100.0,
        help="Width axis value in [70, 100] for output font (default: 100)",
    )
    glyph_p.add_argument(
        "--size",
        type=int,
        default=300,
        help="Panel square size in pixels (default: 300)",
    )
    glyph_p.add_argument(
        "--sources-dir",
        type=Path,
        default=Path("sources"),
        help="Directory containing upstream Variable OTFs (default: sources)",
    )
    glyph_p.add_argument(
        "--dist-dir",
        type=Path,
        default=Path("dist"),
        help="Distribution directory containing built fonts (default: dist)",
    )
    glyph_p.add_argument(
        "-o",
        "--output",
        type=Path,
        required=True,
        help="Output PNG file path",
    )

    line_p = subparsers.add_parser(
        "line",
        help="Render a multi-row line specimen PNG across (wdth, wght) presets",
        suggest_on_error=True,
    )
    line_p.add_argument(
        "--region",
        choices=list(REGIONS.keys()),
        default="jp",
        help="Target region key (default: jp)",
    )
    line_p.add_argument(
        "--style",
        choices=list(STYLES.keys()),
        default="sans",
        help="Target style: sans or serif (default: sans)",
    )
    line_p.add_argument(
        "--text",
        required=True,
        help="Specimen text string to render",
    )
    line_p.add_argument(
        "--presets",
        default="100:900,75:900,70:900,70:700",
        help="Comma-separated 'wdth:wght' pairs (default: '100:900,75:900,70:900,70:700')",
    )
    line_p.add_argument(
        "--scale",
        type=float,
        default=0.12,
        help="Pixels per UPM unit (default: 0.12 -> 120 px per 1000 UPM)",
    )
    line_p.add_argument(
        "--dist-dir",
        type=Path,
        default=Path("dist"),
        help="Distribution directory containing built fonts (default: dist)",
    )
    line_p.add_argument(
        "-o",
        "--output",
        type=Path,
        required=True,
        help="Output PNG file path",
    )

    return parser


def main() -> None:
    parser = build_parser()
    args = parser.parse_args()

    if args.command == "glyph":
        cp = parse_codepoint(args.char)
        u_only, o_only = render_glyph_diff(
            region_key=args.region,
            style_key=args.style,
            cp=cp,
            wght=args.wght,
            wdth=args.wdth,
            size=args.size,
            out_path=args.output,
            sources_dir=args.sources_dir,
            dist_dir=args.dist_dir,
        )
        print(
            f"[OK] Wrote {args.output} (U+{cp:04X} '{chr(cp)}', "
            f"wght={args.wght:g}, wdth={args.wdth:g}, "
            f"upstream-only px={u_only}, output-only px={o_only})"
        )
    elif args.command == "line":
        presets = parse_presets(args.presets)
        render_line_specimen(
            region_key=args.region,
            style_key=args.style,
            text=args.text,
            presets=presets,
            scale=args.scale,
            out_path=args.output,
            dist_dir=args.dist_dir,
        )
        preset_str = ", ".join(f"{d:g}:{w:g}" for d, w in presets)
        print(f"[OK] Wrote {args.output} ({len(presets)} rows: {preset_str})")


if __name__ == "__main__":
    main()
