# Verification and release packaging

* Assert that target directories exist and all expected files from the build manifest or preset matrix are present on disk before iterating. Never treat an empty directory or partial build as passing.
* Validate static manifest `(wdth, wght)` coordinate pairs directly (rejecting empty manifests, duplicate pairs, and coordinates outside `VF_MASTER_WIDTHS` / `VF_MASTER_WEIGHTS`) rather than checking entry counts alone.
* Distinguish supplied vs. omitted expected axes in `verify_static_fonts`: when `static_manifest` is supplied, verify exact `(wdth, wght)` pair set equality if both `expected_wdth` and `expected_wght` are given, check only the supplied axis's value set if only one is given (without falling back to `DEFAULT_STATIC_*` defaults), and check only non-emptiness, uniqueness, and axis bounds if both are `None`; fall back to `DEFAULT_STATIC_WIDTHS` / `DEFAULT_STATIC_WEIGHTS` for omitted axes only when `static_manifest` is `None`.
* Build per-style release bundles in a temporary staging directory and atomically replace the target release directory on completion so stale archives from earlier runs cannot persist alongside new outputs.
* Verify exact set equality between the build manifest, on-disk release archives, and `SHA256SUMS.txt`.
