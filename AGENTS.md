# AGENTS.md

GenSou Fonts (`gensou-fonts`) is a Python build and verification pipeline that synthesizes two-axis (`wght` 250-900 x `wdth` 70-100) TrueType Variable Fonts and condensed static instances from Adobe Source Han Sans and Source Han Serif Variable OTF subsets.


## Commands

* Install dependencies with `uv sync`.
* Fetch and verify upstream sources with `uv run python scripts/build/fetch_sources.py --region jp --style all`.
* Build variable and static fonts and verify them with `uv run python scripts/build/build_all.py --region jp --style all --bail`.
* Run regression and invariant checks with `uv run python scripts/verify/verify.py --region jp --style all --bail`, or specify expected static font width/weight combinations with `uv run python scripts/verify/verify.py --bail --region JP --wdth 70,75,80,88 --wght 400,700`.
* Run unit tests and pipeline contract checks, which need no built fonts, with `uv run python -m unittest discover -s tests -v`. Add regression tests for bug fixes under `tests/{build,verify,tools}/`.
* Check lint and formatting with `uv run ruff check` and `uv run ruff format --check`.
* Compare two builds table by table with `uv run python scripts/tools/compare_builds.py <before>/jp dist/jp`, where `<before>` is a copy of `dist/` built from `main`.
* Render glyph diff or line specimen PNGs with `uv run python scripts/tools/preview.py glyph --style sans --char 弣 -o diff.png` and `uv run python scripts/tools/preview.py line --style sans --text "機械翻訳" -o line.png`.
* Package release archives with `uv run python scripts/tools/package_release.py --region jp --style all`.


## Core rules

* Keep font binaries and release archives reproducible via `SOURCE_DATE_EPOCH` (configured as `FONT_SOURCE_DATE_EPOCH` in `scripts/config.py` and bumped together with `FONT_VERSION`). Every entry point that writes fonts calls `ensure_source_date_epoch()` itself. Retain SIL Open Font License metadata and style-specific copyright notices across all outputs.
* Keep glyph and metric tables byte-identical across performance and refactoring changes (checked with `scripts/tools/compare_builds.py`), and pass the verification suite before finishing.
* Reject missing directories, empty globs, out-of-range axis coordinates, incomplete manifests, missing SHA-256 pins for supported regions, and missing release documents (`LICENSE`, `README.md`, `README.ja.md`) with an explicit error instead of skipping or clamping silently.
* Keep checks that need no built fonts in `tests/`, not in `scripts/verify/`.


## Domain guides

* Read [.agents/docs/glyph-synthesis-and-metrics.md](.agents/docs/glyph-synthesis-and-metrics.md) when modifying outline condensation, cubic-to-quadratic conversion, or sidebearing checks in `scripts/build/vf_synthesis.py` or `scripts/verify/verify_glyphs.py`.
* Read [.agents/docs/opentype-tables-and-naming.md](.agents/docs/opentype-tables-and-naming.md) when modifying variation or layout tables (`avar`, `STAT`, `fvar`, `GPOS`, `GDEF`), `name` records, or static instantiation in `scripts/build/vf_tables.py`, `scripts/build/vf_gpos.py`, `scripts/build/export_static.py`, or `scripts/verify/verify_tables.py`.
* Read [.agents/docs/verification-and-release.md](.agents/docs/verification-and-release.md) when modifying verification checks or release packaging in `scripts/verify/verify.py`, `scripts/verify/verify_tables.py`, `scripts/verify/verify_contracts.py`, or `scripts/tools/package_release.py`.
* Read [sources/README.md](sources/README.md) when checking upstream Source Han OTF specifications, glyph counts, or SHA-256 pins.
* Read [docs/limitations.md](docs/limitations.md) when checking which OpenType tables are omitted from `v0.100`.
