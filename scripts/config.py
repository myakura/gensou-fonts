"""
Configuration and multi-region / multi-style metadata for GenSou Fonts.
Currently enables only the JP subset of Adobe Source Han Sans & Source Han Serif (SC, TC, HK, and KR entries are defined but not yet supported).
"""

import hashlib
import os
import shutil
from dataclasses import dataclass
from datetime import UTC, datetime
from enum import IntEnum
from pathlib import Path
from typing import NamedTuple


def ensure_source_date_epoch() -> int:
    """
    Ensure `SOURCE_DATE_EPOCH` is set in `os.environ` for reproducible fontTools
    (`head.modified`) and release ZIP builds. Uses the existing environment variable
    if set (requiring an integer timestamp >= 1980-01-01 UTC for ZIP compatibility),
    otherwise defaults to the release epoch `FONT_SOURCE_DATE_EPOCH`.
    """
    existing = os.environ.get("SOURCE_DATE_EPOCH")
    if existing:
        try:
            epoch = int(existing)
        except ValueError as exc:
            raise ValueError(
                f"SOURCE_DATE_EPOCH must be an integer Unix timestamp, got {existing!r}"
            ) from exc
        if epoch < MIN_SOURCE_DATE_EPOCH:
            raise ValueError(
                f"SOURCE_DATE_EPOCH must be >= {MIN_SOURCE_DATE_EPOCH} (1980-01-01 UTC) "
                f"for ZIP timestamp compatibility, got {epoch}"
            )
        return epoch
    os.environ["SOURCE_DATE_EPOCH"] = str(FONT_SOURCE_DATE_EPOCH)
    return FONT_SOURCE_DATE_EPOCH


class WindowsLangID(IntEnum):
    JAPANESE = 0x0411
    SIMPLIFIED_CHINESE_PRC = 0x0804
    TRADITIONAL_CHINESE_TAIWAN = 0x0404
    TRADITIONAL_CHINESE_HONG_KONG = 0x0C04
    KOREAN = 0x0412


class WidthInfo(NamedTuple):
    en_full: str
    ps_short: str
    os2_us_width_class: int


class WeightInfo(NamedTuple):
    en_name: str
    ps_short: str
    os2_us_weight_class: int
    is_bold_ribbi: bool


type MasterKey = tuple[float, float]


def compute_sha256(path: Path) -> str:
    with path.open("rb") as f:
        return hashlib.file_digest(f, "sha256").hexdigest()


def replace_dir_atomic(staging_dir: Path, target_dir: Path, backup_dir: Path) -> None:
    """
    Swap `staging_dir` into `target_dir`, keeping `backup_dir` until replacement
    completes and restoring it on any failure or interruption (`BaseException`).
    """
    if backup_dir.exists():
        shutil.rmtree(backup_dir)
    had_existing = target_dir.exists()
    replaced = False
    try:
        if had_existing:
            target_dir.replace(backup_dir)
        staging_dir.replace(target_dir)
        replaced = True
        staging_dir.mkdir(parents=True, exist_ok=True)
    except BaseException:
        if (
            not replaced
            and had_existing
            and backup_dir.exists()
            and not target_dir.exists()
        ):
            backup_dir.replace(target_dir)
        raise
    if backup_dir.exists():
        shutil.rmtree(backup_dir)


def verify_source_sha256(path: Path, style: StyleConfig, region: RegionConfig) -> None:
    """Compare `path` against `style.expected_sha256(region)` and raise `ValueError` on mismatch."""
    expected = style.expected_sha256(region)
    if expected is None:
        if region.supported:
            raise ValueError(
                f"Missing SHA-256 pin for supported region '{region.key}' ({style.key}): {path}"
            )
        return
    actual = compute_sha256(path)
    if actual != expected:
        raise ValueError(
            f"SHA-256 mismatch for {path}:\n"
            f"  expected: {expected}\n"
            f"  actual:   {actual}"
        )


def default_worker_count() -> int:
    """
    Return the worker process count for parallel build and verification steps.
    Honors `GENSOU_WORKERS` when set (raising ValueError if < 1), otherwise
    defaults to `min(os.cpu_count() or 1, 8)`.
    """
    env_val = os.environ.get("GENSOU_WORKERS")
    if env_val is not None:
        workers = int(env_val)
        if workers < 1:
            raise ValueError(f"GENSOU_WORKERS must be >= 1, got {workers}")
        return workers
    return max(1, min(os.cpu_count() or 1, 8))


def parse_region_tokens(spec: str) -> list[str]:
    """Parse a comma-separated region specifier (e.g. `'jp'`, `'JP'`, `'all'`) into supported region keys."""
    if not spec.strip():
        raise ValueError("At least one region must be specified.")
    valid = {*REGIONS.keys(), "all"}
    items: list[str] = []
    for part in spec.split(","):
        val = part.strip().lower()
        if not val:
            raise ValueError(f"Empty region entry in '{spec}'.")
        if val not in valid:
            raise ValueError(
                f"Invalid region '{part.strip()}': choose from {sorted(valid)}"
            )
        if val != "all":
            ensure_supported_region(REGIONS[val])
        if val not in items:
            items.append(val)
    if "all" in items:
        return [k for k, r in REGIONS.items() if r.supported]
    return items


def parse_int_tokens(spec: str, flag_name: str) -> list[int]:
    """Parse a comma-separated integer specifier (e.g. `'70,75,80'`) into a list of ints."""
    if not spec.strip():
        raise ValueError(f"At least one value must be provided for {flag_name}.")
    values: list[int] = []
    for part in spec.split(","):
        s = part.strip()
        if not s:
            raise ValueError(f"Empty value in {flag_name}: '{spec}'.")
        try:
            values.append(int(s))
        except ValueError as exc:
            raise ValueError(f"Invalid integer '{s}' for {flag_name}") from exc
    return values


@dataclass(frozen=True, slots=True)
class RegionConfig:
    key: str
    code: str
    upstream_code: str
    lang_id: int
    sans_name_local: str
    sans_name_en: str
    sans_name_ps: str
    serif_name_local: str
    serif_name_en: str
    serif_name_ps: str
    width_names_local: frozendict[int, str]
    supported: bool = False


def ensure_supported_region(region: RegionConfig) -> None:
    if not region.supported:
        raise ValueError(
            f"Region '{region.key}' ({region.code}, upstream {region.upstream_code}) "
            f"is not yet verified/enabled in this release. Currently supported: ['jp']."
        )


@dataclass(frozen=True, slots=True)
class CondensationParams:
    """
    Geometric and optical condensation parameters for `wdth=70` master synthesis.
    Derived from empirical stem/counter measurements against Source Han VF and
    condensed Japanese UI/display typefaces.
    """

    target_wdth_ratio: float = 0.70
    skel_scale_fullwidth: float = 0.735
    skel_scale_narrow: float = 0.72
    skel_scale_edge_or_tiling: float = 0.70
    skel_scale_proportional: float = 0.73
    skel_scale_yakumono: float = 0.85
    stroke_scale_yakumono: float = 0.95
    round_yakumono_scale: float = 0.92
    tabular_digit_adv_ratio: float = 0.80
    combining_mark_pos_scale: float = 0.80
    empty_prop_adv_ratio: float = 0.76
    prop_sb_scale: float = 0.76
    prop_weight_decay: float = 0.06
    yakumono_open_lsb_scale: float = 0.28
    yakumono_open_rsb_scale: float = 0.75
    yakumono_close_lsb_scale: float = 0.75
    yakumono_close_rsb_scale: float = 0.28
    yakumono_center_sb_scale: float = 0.48
    yakumono_min_sb_sum: float = 420.0
    yakumono_min_single_sb: float = 220.0
    yakumono_asymmetry_min: float = 160.0
    kana_sb_scale: float = 0.35
    kana_min_sb: int = 10
    edge_touch_tol: float = 2.0
    fullwidth_adv_threshold: int = 800
    cjk_alpha_base: float = 0.99
    cjk_alpha_density_slope: float = 0.04
    cjk_alpha_weight_base: float = 0.06
    cjk_alpha_weight_density_slope: float = 0.09
    cjk_alpha_weight_exp: float = 1.15
    cjk_min_sb_sum: float = 12.0
    v_stem_density_min: float = 1.5
    v_stem_density_span: float = 5.5
    scan_y_min: float = -40.0
    scan_y_max: float = 780.0
    scan_y_count: int = 18
    cu2qu_max_err: float = 1.0
    closing_drift_tol: float = 0.5


@dataclass(frozen=True, slots=True)
class StyleConfig:
    key: str
    label_en: str
    source_prefix: str
    source_repo: str
    upstream_release_tag: str
    upstream_version: str
    upstream_variant: str
    sha256_by_region: frozendict[str, str]
    copyright_years: str
    stem_250: float
    stem_900: float
    alpha_prop_base: float
    condensation: CondensationParams = CondensationParams()

    @property
    def gamma_skel(self) -> float:
        """Virtual centerline extrapolation factor: T_250 / (T_900 - T_250)."""
        return self.stem_250 / (self.stem_900 - self.stem_250)

    def source_filename(self, region: RegionConfig) -> str:
        return f"{self.source_prefix}{region.upstream_code}-VF.otf"

    def source_path(self, sources_dir: Path, region: RegionConfig) -> Path:
        return sources_dir / region.key / self.source_filename(region)

    def vf_filename(self, region: RegionConfig) -> str:
        _, family_ps, _ = self.family_names(region)
        return f"{family_ps}-VF.ttf"

    def vf_path(self, dist_dir: Path, region: RegionConfig) -> Path:
        return dist_dir / region.key / "variable" / self.vf_filename(region)

    def source_url(self, region: RegionConfig) -> str:
        fname = self.source_filename(region)
        return (
            f"https://github.com/adobe-fonts/{self.source_repo}"
            f"/raw/{self.upstream_release_tag}/Variable/OTF/Subset/{fname}"
        )

    def expected_sha256(self, region: RegionConfig) -> str | None:
        return self.sha256_by_region.get(region.key)

    def family_names(self, region: RegionConfig) -> tuple[str, str, str]:
        """Return (family_en, family_ps, family_local)."""
        if self.key == "sans":
            return (
                region.sans_name_en,
                region.sans_name_ps,
                region.sans_name_local,
            )
        return (
            region.serif_name_en,
            region.serif_name_ps,
            region.serif_name_local,
        )

    def copyright_notice(self, region: RegionConfig) -> str:
        family_en, _, family_local = self.family_names(region)
        return (
            f"© {self.copyright_years} Adobe (http://www.adobe.com/), with Reserved Font Name 'Source'. "
            f"© 2026 矢倉 眞隆 (Masataka Yakura) (ゲンソウフォント / GenSou Fonts: {family_local} / {family_en}), "
            f"licensed under the SIL Open Font License 1.1."
        )

    def version_string(self, region: RegionConfig) -> str:
        return (
            f"Version {FONT_VERSION}; based on {self.source_prefix}{region.upstream_code}-VF "
            f"{self.upstream_version} ({self.upstream_release_tag})"
        )


OFL_LICENSE_DESCRIPTION = (
    "This Font Software is licensed under the SIL Open Font License, Version 1.1."
)
OFL_LICENSE_URL = "https://openfontlicense.org"


REGIONS: frozendict[str, RegionConfig] = frozendict(
    {
        "jp": RegionConfig(
            key="jp",
            code="JP",
            upstream_code="JP",
            lang_id=WindowsLangID.JAPANESE,
            sans_name_local="ゲンソウゴシック JP",
            sans_name_en="GenSou Sans JP",
            sans_name_ps="GenSouSansJP",
            serif_name_local="ゲンソウ明朝 JP",
            serif_name_en="GenSou Serif JP",
            serif_name_ps="GenSouSerifJP",
            width_names_local=frozendict(
                {
                    70: "エクストラコンデンス",
                    75: "コンデンス",
                    80: "ミディアムコンデンス",
                    88: "セミコンデンス",
                    94: "ナロー",
                    100: "標準",
                }
            ),
            supported=True,
        ),
        "sc": RegionConfig(
            key="sc",
            code="SC",
            upstream_code="CN",
            lang_id=WindowsLangID.SIMPLIFIED_CHINESE_PRC,
            sans_name_local="源想黑体 SC",
            sans_name_en="GenSou Sans SC",
            sans_name_ps="GenSouSansSC",
            serif_name_local="源想宋体 SC",
            serif_name_en="GenSou Serif SC",
            serif_name_ps="GenSouSerifSC",
            width_names_local=frozendict(
                {
                    70: "特窄",
                    75: "窄体",
                    80: "中窄",
                    88: "半窄",
                    94: "微窄",
                    100: "标准",
                }
            ),
            supported=False,
        ),
        "tc": RegionConfig(
            key="tc",
            code="TC",
            upstream_code="TW",
            lang_id=WindowsLangID.TRADITIONAL_CHINESE_TAIWAN,
            sans_name_local="源想黑體 TC",
            sans_name_en="GenSou Sans TC",
            sans_name_ps="GenSouSansTC",
            serif_name_local="源想明體 TC",
            serif_name_en="GenSou Serif TC",
            serif_name_ps="GenSouSerifTC",
            width_names_local=frozendict(
                {
                    70: "特窄",
                    75: "窄體",
                    80: "中窄",
                    88: "半窄",
                    94: "微窄",
                    100: "標準",
                }
            ),
            supported=False,
        ),
        "hk": RegionConfig(
            key="hk",
            code="HK",
            upstream_code="HK",
            lang_id=WindowsLangID.TRADITIONAL_CHINESE_HONG_KONG,
            sans_name_local="源想黑體 HK",
            sans_name_en="GenSou Sans HK",
            sans_name_ps="GenSouSansHK",
            serif_name_local="源想明體 HK",
            serif_name_en="GenSou Serif HK",
            serif_name_ps="GenSouSerifHK",
            width_names_local=frozendict(
                {
                    70: "特窄",
                    75: "窄體",
                    80: "中窄",
                    88: "半窄",
                    94: "微窄",
                    100: "標準",
                }
            ),
            supported=False,
        ),
        "kr": RegionConfig(
            key="kr",
            code="KR",
            upstream_code="KR",
            lang_id=WindowsLangID.KOREAN,
            sans_name_local="겐소 고딕 KR",
            sans_name_en="GenSou Sans KR",
            sans_name_ps="GenSouSansKR",
            serif_name_local="겐소 명조 KR",
            serif_name_en="GenSou Serif KR",
            serif_name_ps="GenSouSerifKR",
            width_names_local=frozendict(
                {
                    70: "엑스트라컨덴스드",
                    75: "컨덴스드",
                    80: "미디엄컨덴스드",
                    88: "세미컨덴스드",
                    94: "내로우",
                    100: "보통",
                }
            ),
            supported=False,
        ),
    }
)

STYLES: frozendict[str, StyleConfig] = frozendict(
    {
        "sans": StyleConfig(
            key="sans",
            label_en="Sans",
            source_prefix="SourceHanSans",
            source_repo="source-han-sans",
            upstream_release_tag="2.005R",
            upstream_version="2.005",
            upstream_variant="Variable OTF Subset (CFF2)",
            sha256_by_region=frozendict(
                {
                    "jp": "5dbeb03f613a12fa8498bf91df1eb9c13c731f587c637295d2eca9a4c6166deb",
                }
            ),
            copyright_years="2014-2025",
            stem_250=29.0,
            stem_900=150.0,
            alpha_prop_base=0.94,
        ),
        "serif": StyleConfig(
            key="serif",
            label_en="Serif",
            source_prefix="SourceHanSerif",
            source_repo="source-han-serif",
            upstream_release_tag="2.003R",
            upstream_version="2.003",
            upstream_variant="Variable OTF Subset (CFF2)",
            sha256_by_region=frozendict(
                {
                    "jp": "d3166f21403628366adc1c7eeb11ec788217e3384bfaebb48e3a53f798ac3704",
                }
            ),
            copyright_years="2017-2024",
            stem_250=44.5,
            stem_900=142.0,
            alpha_prop_base=0.95,
        ),
    }
)

FONT_VERSION = "0.100"
MIN_SOURCE_DATE_EPOCH = int(datetime(1980, 1, 1, tzinfo=UTC).timestamp())
FONT_SOURCE_DATE_EPOCH = int(datetime(2026, 1, 1, tzinfo=UTC).timestamp())

WIDTH_META: frozendict[int, WidthInfo] = frozendict(
    {
        70: WidthInfo("ExtraCondensed", "ExtraCond", 2),
        75: WidthInfo("Condensed", "Cond", 3),
        80: WidthInfo("MediumCondensed", "MedCond", 4),
        88: WidthInfo("SemiCondensed", "SemiCond", 4),
        94: WidthInfo("Narrow", "Narrow", 4),
        100: WidthInfo("Normal", "Normal", 5),
    }
)

WEIGHT_META: frozendict[int, WeightInfo] = frozendict(
    {
        250: WeightInfo("ExtraLight", "ExtraLight", 250, False),
        300: WeightInfo("Light", "Light", 300, False),
        400: WeightInfo("Regular", "Regular", 400, False),
        500: WeightInfo("Medium", "Medium", 500, False),
        600: WeightInfo("SemiBold", "SemiBold", 600, False),
        700: WeightInfo("Bold", "Bold", 700, True),
        900: WeightInfo("Black", "Black", 900, False),
    }
)

DEFAULT_STATIC_WIDTHS = [70, 75, 80, 88]
DEFAULT_STATIC_WEIGHTS = [400, 500, 700, 900]

VF_NAMED_WIDTHS = [70, 75, 80, 88, 100]
VF_NAMED_WEIGHTS = [250, 300, 400, 500, 600, 700, 900]
VF_MASTER_WEIGHTS = [250.0, 400.0, 900.0]
VF_MASTER_WIDTHS = [100.0, 70.0]
