"""
Visual preview and upstream diff PNG generator for GenSou Fonts.

Provides two subcommands using only `fontTools`, `numpy`, and standard library `zlib`:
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
import struct
import sys
import tempfile
import zlib
from pathlib import Path

import numpy as np
from fontTools.pens.basePen import BasePen
from fontTools.ttLib import TTFont
from fontTools.varLib.varStore import VarStoreInstancer

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
import itertools

from scripts.build.vf_tables import HORIZONTAL_GPOS_FEATURES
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
    with tempfile.NamedTemporaryFile(
        dir=path.parent, prefix=f".{path.name}.", suffix=".tmp", delete=False
    ) as tmp_f:
        tmp_path = Path(tmp_f.name)
        tmp_f.write(png_bytes)
    tmp_path.replace(path)


def parse_codepoint(spec: str) -> int:
    """Parse a single character ('弣') or hexadecimal codepoint ('5f23', '0x5f23', 'U+5F23')."""
    s = spec.strip()
    if not s:
        raise ValueError("Character/codepoint specification must not be empty")
    if s.upper().startswith(("U+", "0X")):
        return int(s[2:], 16)  # noqa: FURB166 — U+ is not a Python int literal prefix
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


MAX_GLYPH_CANVAS_SIZE = 4096
MAX_SPECIMEN_WIDTH_PX = 16384
MAX_SPECIMEN_ROW_HEIGHT_PX = 4096
MAX_SPECIMEN_PRESETS = 32


def parse_presets(spec: str) -> list[tuple[float, float]]:
    """Parse comma-separated `wdth:wght` pairs such as `100:900,75:900,70:900,70:700`."""
    if not spec.strip():
        raise ValueError("At least one 'wdth:wght' preset is required")
    presets: list[tuple[float, float]] = []
    for item in spec.split(","):
        part = item.strip()
        if not part:
            raise ValueError(f"Empty preset entry in '{spec}'")
        if ":" not in part:
            raise ValueError(
                f"Invalid preset '{part}': expected 'wdth:wght' (e.g. '70:900')"
            )
        wdth_s, wght_s = part.split(":", 1)
        wdth, wght = float(wdth_s), float(wght_s)
        validate_axes(wdth, wght)
        presets.append((wdth, wght))
    if len(presets) > MAX_SPECIMEN_PRESETS:
        raise ValueError(
            f"Too many presets ({len(presets)}): maximum is {MAX_SPECIMEN_PRESETS}"
        )
    return presets


def parse_features(spec: str) -> tuple[str, ...]:
    """Parse comma-separated horizontal GPOS feature tags (e.g. `'palt,kern'`)."""
    if not spec.strip():
        return ()
    features: list[str] = []
    for item in spec.split(","):
        tag = item.strip()
        if not tag:
            raise ValueError(f"Empty feature entry in '{spec}'")
        if tag not in HORIZONTAL_GPOS_FEATURES:
            raise ValueError(
                f"Unsupported GPOS feature '{tag}': choose from {sorted(HORIZONTAL_GPOS_FEATURES)}"
            )
        if tag not in features:
            features.append(tag)
    return tuple(features)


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
    if not (32 <= size <= MAX_GLYPH_CANVAS_SIZE):
        raise ValueError(
            f"Canvas size must be in [32, {MAX_GLYPH_CANVAS_SIZE}] px, got {size}"
        )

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
    font: TTFont,
    gs,
    gnames: list[str],
    features: tuple[str, ...] = (),
) -> tuple[list[float], list[float], list[float]]:
    """
    Evaluate horizontal GPOS features (`halt`, `kern`, `mark`, `palt`) for `gnames`
    at `gs.location`, returning `(x_placements, y_placements, x_advances)`.

    Glyphs start with their `hmtx` advance widths (`gs[g].width`) and zero placement
    offsets. Per OpenType GPOS LookupType 4 (`MarkBasePos`), only mark glyphs matched
    to a preceding covered base glyph by an active `MarkBasePos` subtable have `x_adv`
    zeroed and their anchor offset (`bx - mx`, `by - my`) propagated from the matched
    base glyph after all active lookups settle; unattached marks retain their `hmtx`
    advance widths, and subsequent `SinglePos`/`PairPos` adjustments on either base or
    mark glyphs are preserved.
    """
    n = len(gnames)
    x_pla = [0.0] * n
    y_pla = [0.0] * n
    x_adv = [float(gs[g].width) for g in gnames]
    for tag in features:
        if tag not in HORIZONTAL_GPOS_FEATURES:
            raise ValueError(
                f"Unsupported GPOS feature '{tag}': choose from {sorted(HORIZONTAL_GPOS_FEATURES)}"
            )
    if not features or "GPOS" not in font:
        return x_pla, y_pla, x_adv

    gpos = font["GPOS"].table
    gdef_classes: dict[str, int] = {}
    vsi: VarStoreInstancer | None = None
    if "GDEF" in font:
        gdef = font["GDEF"].table
        if getattr(gdef, "GlyphClassDef", None) is not None:
            gdef_classes = gdef.GlyphClassDef.classDefs
        if getattr(gdef, "VarStore", None) is not None and "fvar" in font:
            vsi = VarStoreInstancer(gdef.VarStore, font["fvar"].axes, gs.location)

    attached_marks: dict[int, int] = {}

    def eval_val(obj: object, val_attr: str, dev_attr: str) -> float:
        if obj is None:
            return 0.0
        val = float(getattr(obj, val_attr, 0) or 0)
        dev = getattr(obj, dev_attr, None)
        if (
            dev is not None
            and getattr(dev, "DeltaFormat", 0) == 0x8000
            and vsi is not None
        ):
            var_idx = (dev.StartSize << 16) + dev.EndSize
            val += float(round(vsi[var_idx]))
        return val

    feat_set = set(features)
    lookup_indices: set[int] = set()
    for fr in gpos.FeatureList.FeatureRecord:
        if fr.FeatureTag in feat_set:
            lookup_indices.update(fr.Feature.LookupListIndex)

    for li in sorted(lookup_indices):
        lkp = gpos.LookupList.Lookup[li]
        matched_marks_in_lookup: set[int] = set()
        for st_raw in lkp.SubTable:
            st = getattr(st_raw, "ExtSubTable", st_raw)
            ltype = st.LookupType if lkp.LookupType == 9 else lkp.LookupType
            if ltype == 1:
                cov = st.Coverage.glyphs
                cov_map = {g: i for i, g in enumerate(cov)}
                for i, g in enumerate(gnames):
                    if g in cov_map:
                        vr = st.Value[cov_map[g]] if st.Format == 2 else st.Value
                        x_pla[i] += eval_val(vr, "XPlacement", "XPlaDevice")
                        y_pla[i] += eval_val(vr, "YPlacement", "YPlaDevice")
                        x_adv[i] += eval_val(vr, "XAdvance", "XAdvDevice")
            elif ltype == 4:
                m_cov = {g: i for i, g in enumerate(st.MarkCoverage.glyphs)}
                b_cov = {g: i for i, g in enumerate(st.BaseCoverage.glyphs)}
                for i in range(1, n):
                    if i in matched_marks_in_lookup:
                        continue
                    gm = gnames[i]
                    if gm not in m_cov:
                        continue
                    b_idx = i - 1
                    while b_idx >= 0 and (
                        gdef_classes.get(gnames[b_idx]) == 3 or b_idx in attached_marks
                    ):
                        b_idx -= 1
                    if b_idx >= 0 and gnames[b_idx] in b_cov:
                        gb = gnames[b_idx]
                        mr = st.MarkArray.MarkRecord[m_cov[gm]]
                        br = st.BaseArray.BaseRecord[b_cov[gb]]
                        m_anc = mr.MarkAnchor
                        b_anc = (
                            br.BaseAnchor[mr.Class]
                            if 0 <= mr.Class < len(br.BaseAnchor)
                            else None
                        )
                        if m_anc is not None and b_anc is not None:
                            mx = eval_val(m_anc, "XCoordinate", "XDeviceTable")
                            my = eval_val(m_anc, "YCoordinate", "YDeviceTable")
                            bx = eval_val(b_anc, "XCoordinate", "XDeviceTable")
                            by = eval_val(b_anc, "YCoordinate", "YDeviceTable")
                            x_pla[i] = bx - mx
                            y_pla[i] = by - my
                            x_adv[i] = 0.0
                            attached_marks[i] = b_idx
                            matched_marks_in_lookup.add(i)
        if any(
            (
                getattr(s, "ExtSubTable", s).LookupType
                if lkp.LookupType == 9
                else lkp.LookupType
            )
            == 2
            for s in lkp.SubTable
        ):
            for i in range(n - 1):
                g1, g2 = gnames[i], gnames[i + 1]
                for st_raw in lkp.SubTable:
                    st = getattr(st_raw, "ExtSubTable", st_raw)
                    if g1 not in st.Coverage.glyphs:
                        continue
                    if st.Format == 1:
                        pset = st.PairSet[st.Coverage.glyphs.index(g1)]
                        matched = False
                        for pvr in pset.PairValueRecord:
                            if pvr.SecondGlyph == g2:
                                x_adv[i] += eval_val(
                                    pvr.Value1, "XAdvance", "XAdvDevice"
                                )
                                matched = True
                                break
                        if matched:
                            break
                    elif st.Format == 2:
                        c1 = st.ClassDef1.classDefs.get(g1, 0)
                        c2 = st.ClassDef2.classDefs.get(g2, 0)
                        if 0 <= c1 < st.Class1Count and 0 <= c2 < st.Class2Count:
                            vr1 = st.Class1Record[c1].Class2Record[c2].Value1
                            x_adv[i] += eval_val(vr1, "XAdvance", "XAdvDevice")
                            break

    for i in sorted(attached_marks):
        b_idx = attached_marks[i]
        x_pla[i] += x_pla[b_idx] - sum(x_adv[b_idx:i])
        y_pla[i] += y_pla[b_idx]

    return x_pla, y_pla, x_adv


def render_line_specimen(
    region_key: str,
    style_key: str,
    text: str,
    presets: list[tuple[float, float]],
    scale: float,
    out_path: Path,
    dist_dir: Path,
    features: tuple[str, ...] = (),
) -> None:
    if not text:
        raise ValueError("Specimen text must not be empty")
    if not presets:
        raise ValueError("At least one 'wdth:wght' preset is required")
    if len(presets) > MAX_SPECIMEN_PRESETS:
        raise ValueError(
            f"Too many presets ({len(presets)}): maximum is {MAX_SPECIMEN_PRESETS}"
        )
    if scale <= 0.0:
        raise ValueError(f"Scale must be > 0, got {scale}")

    row_height = max(1, round(1100.0 * scale))
    width_px = max(16, round(len(text) * 1000.0 * scale) + 10)
    if row_height > MAX_SPECIMEN_ROW_HEIGHT_PX or width_px > MAX_SPECIMEN_WIDTH_PX:
        raise ValueError(
            f"Specimen dimensions ({width_px}x{row_height} px per row) exceed maximum "
            f"({MAX_SPECIMEN_WIDTH_PX}x{MAX_SPECIMEN_ROW_HEIGHT_PX} px); reduce --scale or --text length."
        )

    region = REGIONS[region_key]
    ensure_supported_region(region)
    style = STYLES[style_key]
    _, family_ps, _ = style.family_names(region)

    vf_path = dist_dir / region.key / "variable" / f"{family_ps}-VF.ttf"
    if not vf_path.exists():
        raise FileNotFoundError(f"Missing built Variable Font: {vf_path}")

    rows: list[np.ndarray] = []

    with TTFont(vf_path) as o_font:
        cmap = o_font.getBestCmap()
        for ch in text:
            if ord(ch) not in cmap:
                raise ValueError(
                    f"Character '{ch}' (U+{ord(ch):04X}) is not mapped in {vf_path.name}"
                )
        gnames = [cmap[ord(ch)] for ch in text]

        for idx, (wdth, wght) in enumerate(presets):
            gs = o_font.getGlyphSet(
                location={"wght": float(wght), "wdth": float(wdth)}, normalized=False
            )
            x_pla, y_pla, x_adv = apply_gpos_layout(o_font, gs, gnames, features)
            x_cursor = 0.0
            line_contours: list[list[tuple[float, float]]] = []
            for gname, dx, dy, adv in zip(gnames, x_pla, y_pla, x_adv):
                pen = FlattenPen(gs)
                gs[gname].draw(pen)
                for contour in pen.contours:
                    line_contours.append(
                        [(px + x_cursor + dx, py + dy) for px, py in contour]
                    )
                x_cursor += adv

            mask = rasterize_contours(
                line_contours, width_px, row_height, 0.0, 900.0, scale
            )
            img = np.full((row_height, width_px, 3), 255, dtype=np.uint8)
            img[mask] = 0
            rows.append(img)
            if idx + 1 < len(presets):
                rows.append(np.full((6, width_px, 3), 200, dtype=np.uint8))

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
        "-o", "--output", type=Path, required=True, help="Output PNG file path"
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
        preset_str = ", ".join(f"{d:g}:{w:g}" for d, w in presets)
        print(f"[OK] Wrote {args.output} ({len(presets)} rows: {preset_str})")


if __name__ == "__main__":
    main()
