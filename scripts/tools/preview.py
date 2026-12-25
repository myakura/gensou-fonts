"""
Visual preview and upstream diff PNG generator for GenSou Fonts.

Provides two subcommands using `fontTools`, `uharfbuzz`, `numpy`, and standard library `zlib`:
1. `glyph`: Render a 3-panel comparison PNG (left: upstream Source Han VF at `wght`,
   middle: built GenSou VF at `wght` x `wdth`, right: pixel diff overlay with red =
   upstream-only and blue = output-only).
2. `line`: Render a multi-row specimen PNG comparing a text string across multiple
   `(wdth, wght)` presets.

Usage:
  uv run python scripts/tools/preview.py glyph --style sans --char 弣 --wght 900 --wdth 100 -o diff.png
  uv run python scripts/tools/preview.py line --style sans --text "機械翻訳の品質" -o line.png
"""

import argparse
import io
import itertools
import math
import os
import struct
import sys
import tempfile
import zlib
from collections.abc import Iterable, Mapping, Sequence
from pathlib import Path

import numpy as np
import uharfbuzz as hb
from fontTools.pens.basePen import BasePen
from fontTools.ttLib import TTFont

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

from scripts.build.vf_gpos import HORIZONTAL_GPOS_FEATURES
from scripts.build.vf_tables import patch_unmapped_uvs_base_chars
from scripts.config import (
    REGIONS,
    STYLES,
    VF_MASTER_WEIGHTS,
    VF_MASTER_WIDTHS,
    ensure_supported_region,
    parse_region_tokens,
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
        for (xa, ya), (xb, yb) in itertools.pairwise(pts):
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
    tmp_path: Path | None = None
    try:
        with tempfile.NamedTemporaryFile(
            dir=path.parent, prefix=f".{path.name}.", suffix=".tmp", delete=False
        ) as tmp_f:
            tmp_path = Path(tmp_f.name)
            tmp_f.write(png_bytes)
        tmp_path.replace(path)
    except BaseException:
        if tmp_path is not None:
            tmp_path.unlink(missing_ok=True)
        raise


def _parse_hex_codepoint(hex_part: str, raw_spec: str) -> int:
    if not hex_part or not all(c in "0123456789abcdefABCDEF" for c in hex_part):
        raise ValueError(
            f"Invalid character or hex codepoint '{raw_spec}': "
            "pass a single character or hex codepoint like U+5F23"
        )
    cp = int(hex_part, 16)
    if not (0 <= cp <= 0x10FFFF):
        raise ValueError(
            f"Codepoint U+{cp:X} from '{raw_spec}' is outside Unicode range U+0000..U+10FFFF"
        )
    return cp


def parse_codepoint(spec: str) -> int:
    """Parse a single character ('弣') or hexadecimal codepoint ('5f23', '0x5f23', 'U+5F23')."""
    s = spec.strip()
    if not s:
        raise ValueError("Character/codepoint specification must not be empty")
    if s.upper().startswith(("U+", "0X")):
        return _parse_hex_codepoint(s[2:], spec)
    if len(s) == 1:
        return ord(s)
    return _parse_hex_codepoint(s, spec)


def validate_axes(wdth: float, wght: float) -> None:
    min_wdth, max_wdth = min(VF_MASTER_WIDTHS), max(VF_MASTER_WIDTHS)
    min_wght, max_wght = min(VF_MASTER_WEIGHTS), max(VF_MASTER_WEIGHTS)
    if not math.isfinite(wdth) or not (min_wdth <= wdth <= max_wdth):
        raise ValueError(
            f"wdth={wdth} is outside supported range [{min_wdth}, {max_wdth}]"
        )
    if not math.isfinite(wght) or not (min_wght <= wght <= max_wght):
        raise ValueError(
            f"wght={wght} is outside supported range [{min_wght}, {max_wght}]"
        )


MAX_GLYPH_CANVAS_SIZE = 4096
MAX_SPECIMEN_WIDTH_PX = 16384
MAX_SPECIMEN_ROW_HEIGHT_PX = 4096
MAX_SPECIMEN_PRESETS = 32


def parse_presets(spec: str) -> list[tuple[float, float]]:
    """Parse comma-separated `wdth:wght` pairs such as `100:900,75:900,70:900,70:700`."""
    presets: list[tuple[float, float]] = []
    if spec.strip():
        for item in spec.split(","):
            part = item.strip()
            if not part:
                raise ValueError(f"Empty preset entry in '{spec}'")
            if ":" not in part:
                raise ValueError(
                    f"Invalid preset '{part}': expected 'wdth:wght' (e.g. '70:900')"
                )
            wdth_s, wght_s = part.split(":", 1)
            presets.append((float(wdth_s), float(wght_s)))
    if not presets:
        raise ValueError("At least one 'wdth:wght' preset is required")
    if len(presets) > MAX_SPECIMEN_PRESETS:
        raise ValueError(
            f"Too many presets ({len(presets)}): maximum is {MAX_SPECIMEN_PRESETS}"
        )
    for wdth, wght in presets:
        validate_axes(wdth, wght)
    return presets


def parse_features(spec: str) -> tuple[str, ...]:
    """Parse comma-separated horizontal GPOS feature tags (e.g. `'palt,kern'`)."""
    if not spec.strip():
        return ()
    validated: list[str] = []
    for item in spec.split(","):
        tag = item.strip()
        if not tag:
            raise ValueError(f"Empty feature entry in '{spec}'")
        if tag not in HORIZONTAL_GPOS_FEATURES:
            raise ValueError(
                f"Unsupported GPOS feature '{tag}': choose from {sorted(HORIZONTAL_GPOS_FEATURES)}"
            )
        if tag not in validated:
            validated.append(tag)
    return tuple(validated)


class OutputPathCollisionError(ValueError):
    """Raised when a preview output path targets or aliases an input font."""


def _try_stat(path: Path) -> os.stat_result | None:
    try:
        return path.stat()
    except OSError:
        return None


def validate_output_path(out_path: Path, input_paths: Iterable[Path]) -> None:
    """Reject `out_path` when it refers to or aliases any input font."""
    out_resolved = out_path.resolve()
    out_stats = [
        st for st in (_try_stat(out_path), _try_stat(out_resolved)) if st is not None
    ]
    for input_path in input_paths:
        input_resolved = input_path.resolve()
        input_stat = _try_stat(input_path)
        if out_resolved == input_resolved or (
            input_stat is not None
            and any(os.path.samestat(out_stat, input_stat) for out_stat in out_stats)
        ):
            raise OutputPathCollisionError(
                f"Output path {out_path} must not overwrite input font {input_path}"
            )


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
    if not (0 <= cp <= 0x10FFFF):
        raise ValueError(
            f"Codepoint U+{cp:X} is outside Unicode range U+0000..U+10FFFF"
        )
    validate_axes(wdth, wght)
    if not (32 <= size <= MAX_GLYPH_CANVAS_SIZE):
        raise ValueError(
            f"Canvas size must be in [32, {MAX_GLYPH_CANVAS_SIZE}] px, got {size}"
        )

    region = REGIONS[region_key]
    ensure_supported_region(region)
    style = STYLES[style_key]

    src_path = style.source_path(sources_dir, region)
    vf_path = style.vf_path(dist_dir, region)
    if not src_path.exists():
        raise FileNotFoundError(f"Missing upstream source font: {src_path}")
    if not vf_path.exists():
        raise FileNotFoundError(f"Missing built Variable Font: {vf_path}")
    validate_output_path(out_path, (src_path, vf_path))

    with TTFont(src_path) as u_font, TTFont(vf_path) as o_font:
        u_cmap = patch_unmapped_uvs_base_chars(u_font)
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

    scale = size / 1300.0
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
    write_png_atomic(
        out_path, np.concatenate([panel_u, sep, panel_o, sep, panel_diff], axis=1)
    )
    return int((mask_u & ~mask_o).sum()), int((~mask_u & mask_o).sum())


def apply_gpos_layout(
    font_bytes: bytes,
    location: Mapping[str, float],
    text: str,
    features: Iterable[str] = (),
) -> tuple[list[int], list[float], list[float], list[float]]:
    """
    Shape `text` with HarfBuzz (`uharfbuzz`) at variation `location` using the requested
    horizontal GPOS `features` (`halt`, `kern`, `mark`, `palt`).

    Returns `(gids, x_placements, y_placements, x_advances)` in font design units.
    """
    enabled = set(features)
    blob = hb.Blob(font_bytes)
    face = hb.Face(blob)
    hb_font = hb.Font(face)
    if location:
        hb_font.set_variations({axis: float(val) for axis, val in location.items()})

    buf = hb.Buffer()
    buf.add_str(text)
    buf.direction = "ltr"
    buf.guess_segment_properties()
    feature_flags = {tag: (tag in enabled) for tag in HORIZONTAL_GPOS_FEATURES}
    hb.shape(hb_font, buf, feature_flags)

    gids = [info.codepoint for info in buf.glyph_infos]
    x_pla = [float(pos.x_offset) for pos in buf.glyph_positions]
    y_pla = [float(pos.y_offset) for pos in buf.glyph_positions]
    x_adv = [float(pos.x_advance) for pos in buf.glyph_positions]
    return gids, x_pla, y_pla, x_adv


def render_line_specimen(
    region_key: str,
    style_key: str,
    text: str,
    presets: Sequence[tuple[float, float]],
    scale: float,
    out_path: Path,
    dist_dir: Path,
    features: Iterable[str] = (),
) -> None:
    if not text:
        raise ValueError("Specimen text must not be empty")
    if not presets:
        raise ValueError("At least one 'wdth:wght' preset is required")
    if len(presets) > MAX_SPECIMEN_PRESETS:
        raise ValueError(
            f"Too many presets ({len(presets)}): maximum is {MAX_SPECIMEN_PRESETS}"
        )
    for wdth, wght in presets:
        validate_axes(wdth, wght)
    if not math.isfinite(scale) or scale <= 0.0:
        raise ValueError(f"Scale must be finite and > 0, got {scale}")
    feature_tags = tuple(features)

    row_height = max(1, round(1100.0 * scale))
    if row_height > MAX_SPECIMEN_ROW_HEIGHT_PX:
        raise ValueError(
            f"Specimen dimensions (row height {row_height} px) exceed maximum "
            f"({MAX_SPECIMEN_WIDTH_PX}x{MAX_SPECIMEN_ROW_HEIGHT_PX} px); reduce --scale."
        )

    region = REGIONS[region_key]
    ensure_supported_region(region)
    style = STYLES[style_key]

    vf_path = style.vf_path(dist_dir, region)
    if not vf_path.exists():
        raise FileNotFoundError(f"Missing built Variable Font: {vf_path}")
    validate_output_path(out_path, (vf_path,))

    font_bytes = vf_path.read_bytes()
    rows: list[np.ndarray] = []

    with TTFont(io.BytesIO(font_bytes)) as o_font:
        cmap = o_font.getBestCmap()
        for ch in text:
            if ord(ch) not in cmap:
                raise ValueError(
                    f"Character '{ch}' (U+{ord(ch):04X}) is not mapped in {vf_path.name}"
                )

        def _check_width(w_px: int) -> None:
            if w_px > MAX_SPECIMEN_WIDTH_PX:
                raise ValueError(
                    f"Specimen dimensions ({w_px}x{row_height} px per row) exceed maximum "
                    f"({MAX_SPECIMEN_WIDTH_PX}x{MAX_SPECIMEN_ROW_HEIGHT_PX} px); reduce --scale or --text length."
                )

        shaped_rows: list[
            tuple[dict[str, float], list[int], list[float], list[float], list[float]]
        ] = []
        max_adv_upm = 0.0
        for wdth, wght in presets:
            location = {"wght": float(wght), "wdth": float(wdth)}
            gids, x_pla, y_pla, x_adv = apply_gpos_layout(
                font_bytes, location, text, feature_tags
            )
            shaped_rows.append((location, gids, x_pla, y_pla, x_adv))
            max_adv_upm = max(max_adv_upm, sum(x_adv))

        base_width_px = max(16, math.ceil(max_adv_upm * scale) + 10)
        _check_width(base_width_px)

        row_imgs: list[np.ndarray] = []
        for location, gids, x_pla, y_pla, x_adv in shaped_rows:
            gs = o_font.getGlyphSet(location=location, normalized=False)
            x_cursor = 0.0
            row_max_x = max_adv_upm
            line_contours: list[list[tuple[float, float]]] = []
            for gid, dx, dy, adv in zip(gids, x_pla, y_pla, x_adv, strict=True):
                pen = FlattenPen(gs)
                gs[o_font.getGlyphName(gid)].draw(pen)
                for contour in pen.contours:
                    shifted = [(px + x_cursor + dx, py + dy) for px, py in contour]
                    line_contours.append(shifted)
                    for sx, _ in shifted:
                        row_max_x = max(row_max_x, sx)
                x_cursor += adv

            row_width_px = max(base_width_px, math.ceil(row_max_x * scale) + 10)
            _check_width(row_width_px)
            mask = rasterize_contours(
                line_contours, row_width_px, row_height, 0.0, 900.0, scale
            )
            img = np.full((row_height, row_width_px, 3), 255, dtype=np.uint8)
            img[mask] = 0
            row_imgs.append(img)

        final_width_px = max(img.shape[1] for img in row_imgs)
        for idx, img in enumerate(row_imgs):
            if img.shape[1] < final_width_px:
                pad = np.full(
                    (row_height, final_width_px - img.shape[1], 3), 255, dtype=np.uint8
                )
                img = np.concatenate([img, pad], axis=1)
            rows.append(img)
            if idx + 1 < len(row_imgs):
                rows.append(np.full((6, final_width_px, 3), 200, dtype=np.uint8))

    write_png_atomic(out_path, np.concatenate(rows, axis=0))


def _add_common_args(sub: argparse.ArgumentParser) -> None:
    sub.add_argument(
        "--region",
        default="jp",
        help="Target supported region (default: jp)",
    )
    sub.add_argument("--style", choices=list(STYLES.keys()), default="sans")
    sub.add_argument("--dist-dir", type=Path, default=Path("dist"))
    sub.add_argument(
        "-o",
        "--output",
        type=Path,
        required=True,
        help="Output PNG file path (must not overwrite an input font or alias)",
    )


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="Render glyph comparison or multi-row line specimen PNGs for GenSou Fonts.",
        suggest_on_error=True,
    )
    subparsers = parser.add_subparsers(dest="command", required=True)

    glyph_p = subparsers.add_parser(
        "glyph",
        help="Render a 3-panel upstream vs output diff PNG for a single glyph",
        suggest_on_error=True,
    )
    _add_common_args(glyph_p)
    glyph_p.add_argument(
        "--char", required=True, help="Single char ('弣') or hex ('5f23', 'U+5F23')"
    )
    glyph_p.add_argument("--wght", type=float, default=900.0)
    glyph_p.add_argument("--wdth", type=float, default=100.0)
    glyph_p.add_argument("--size", type=int, default=300)
    glyph_p.add_argument("--sources-dir", type=Path, default=Path("sources"))

    line_p = subparsers.add_parser(
        "line",
        help="Render a multi-row line specimen PNG across (wdth, wght) presets",
        suggest_on_error=True,
    )
    _add_common_args(line_p)
    line_p.add_argument("--text", required=True, help="Specimen text string to render")
    line_p.add_argument("--presets", default="100:900,75:900,70:900,70:700")
    line_p.add_argument("--scale", type=float, default=0.12)
    line_p.add_argument(
        "--features",
        default="",
        help="Comma-separated GPOS features to apply (e.g. 'palt,kern', 'halt', 'mark')",
    )
    return parser


def main() -> None:
    parser = build_parser()
    args = parser.parse_args()
    try:
        region_keys = parse_region_tokens(args.region)
    except ValueError as exc:
        parser.error(str(exc))
    if len(region_keys) != 1:
        parser.error("--region must specify a single region")
    region_key = region_keys[0]
    if args.command == "glyph":
        try:
            cp = parse_codepoint(args.char)
        except ValueError as exc:
            parser.error(str(exc))
        try:
            u_only, o_only = render_glyph_diff(
                region_key=region_key,
                style_key=args.style,
                cp=cp,
                wght=args.wght,
                wdth=args.wdth,
                size=args.size,
                out_path=args.output,
                sources_dir=args.sources_dir,
                dist_dir=args.dist_dir,
            )
        except (ValueError, FileNotFoundError) as exc:
            parser.error(str(exc))
        print(
            f"[OK] Wrote {args.output} (U+{cp:04X} '{chr(cp)}', "
            f"wght={args.wght:g}, wdth={args.wdth:g}, "
            f"upstream-only px={u_only}, output-only px={o_only})"
        )
    elif args.command == "line":
        try:
            presets = parse_presets(args.presets)
            feats = parse_features(args.features)
        except ValueError as exc:
            parser.error(str(exc))
        try:
            render_line_specimen(
                region_key=region_key,
                style_key=args.style,
                text=args.text,
                presets=presets,
                scale=args.scale,
                out_path=args.output,
                dist_dir=args.dist_dir,
                features=feats,
            )
        except (ValueError, FileNotFoundError) as exc:
            parser.error(str(exc))
        preset_str = ", ".join(f"{d:g}:{w:g}" for d, w in presets)
        print(f"[OK] Wrote {args.output} ({len(presets)} rows: {preset_str})")


if __name__ == "__main__":
    main()
