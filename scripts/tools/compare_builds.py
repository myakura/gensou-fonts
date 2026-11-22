"""
Compare two builds table by table to confirm that a refactor left the fonts unchanged.

Every table must be byte-identical, except `head.checkSumAdjustment` and
`head.modified`, which follow the file layout and `SOURCE_DATE_EPOCH`.

Usage:
  python scripts/tools/compare_builds.py /tmp/dist-main/jp dist/jp
  python scripts/tools/compare_builds.py /tmp/GenSouSansJP-VF.ttf dist/jp/variable/GenSouSansJP-VF.ttf
"""

import argparse
import sys
from pathlib import Path

from fontTools.ttLib import TTFont

HEAD_CHECKSUM_ADJUSTMENT_RANGE = (8, 12)
HEAD_MODIFIED_RANGE = (28, 36)
HEAD_VOLATILE_RANGES = (HEAD_CHECKSUM_ADJUSTMENT_RANGE, HEAD_MODIFIED_RANGE)


def collect_fonts(path: Path) -> dict[str, Path]:
    """Map each `.ttf` under `path` (or `path` itself) to its path relative to `path`."""
    if path.is_file():
        return {path.name: path}
    if not path.is_dir():
        raise FileNotFoundError(f"Build path not found: {path}")
    fonts = {str(p.relative_to(path)): p for p in sorted(path.rglob("*.ttf"))}
    if not fonts:
        raise FileNotFoundError(f"No .ttf files under {path}")
    return fonts


def _table_bytes(font: TTFont, tag: str) -> bytes:
    data = font.reader[tag]
    if tag != "head":
        return data
    masked = bytearray(data)
    for start, end in HEAD_VOLATILE_RANGES:
        masked[start:end] = bytes(end - start)
    return bytes(masked)


def compare_fonts(a_path: Path, b_path: Path) -> list[str]:
    """Return the tags of tables that differ or exist in only one font."""
    with TTFont(a_path, lazy=True) as a_font, TTFont(b_path, lazy=True) as b_font:
        a_tags = set(a_font.reader.keys())
        b_tags = set(b_font.reader.keys())
        diffs = [f"{tag} (only in {a_path})" for tag in sorted(a_tags - b_tags)]
        diffs += [f"{tag} (only in {b_path})" for tag in sorted(b_tags - a_tags)]
        diffs += [
            tag
            for tag in sorted(a_tags & b_tags)
            if _table_bytes(a_font, tag) != _table_bytes(b_font, tag)
        ]
    return diffs


def compare_builds(a: Path, b: Path) -> list[str]:
    """Return one line per missing font or differing table between two builds."""
    a_fonts = collect_fonts(a)
    b_fonts = collect_fonts(b)
    if a.is_file() and b.is_file():
        return [f"{b.name}: {diff}" for diff in compare_fonts(a, b)]

    errors = [
        f"{name}: missing in {b}" for name in sorted(a_fonts.keys() - b_fonts.keys())
    ]
    errors += [
        f"{name}: missing in {a}" for name in sorted(b_fonts.keys() - a_fonts.keys())
    ]
    for name in sorted(a_fonts.keys() & b_fonts.keys()):
        errors += [
            f"{name}: {diff}" for diff in compare_fonts(a_fonts[name], b_fonts[name])
        ]
    return errors


def main() -> None:
    parser = argparse.ArgumentParser(
        description="Check that two builds have byte-identical tables (ignoring head.modified and head.checkSumAdjustment).",
        suggest_on_error=True,
    )
    parser.add_argument(
        "a",
        type=Path,
        help="Font file or build directory (for example a copy of dist/jp built from main)",
    )
    parser.add_argument(
        "b", type=Path, help="Font file or build directory to compare against"
    )
    args = parser.parse_args()

    if args.a.is_file() != args.b.is_file():
        parser.error("Compare two font files or two directories, not one of each.")
    try:
        errors = compare_builds(args.a, args.b)
    except FileNotFoundError as exc:
        parser.error(str(exc))

    if errors:
        print(f"[FAIL] {len(errors)} difference(s):")
        for line in errors:
            print(f"  {line}")
        sys.exit(1)
    print(f"[OK] {len(collect_fonts(args.a))} font(s) have identical tables")


if __name__ == "__main__":
    main()
