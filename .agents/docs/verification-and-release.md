# Verification and release packaging

* Assert that target directories exist and all expected files from the build manifest or preset matrix are present on disk before iterating. Never treat an empty directory or partial build as passing.
* Build per-style release bundles in a temporary staging directory and atomically replace the target release directory on completion so stale archives from earlier runs cannot persist alongside new outputs.
* Verify exact set equality between the build manifest, on-disk release archives, and `SHA256SUMS.txt`.
