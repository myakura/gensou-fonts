# Glyph synthesis and condensation metrics

* Evaluate outline geometry and metrics across all weight and width masters independently instead of extrapolating decisions from a single master (such as `wght=250`) to heavier weights.
* Compute horizontal bounding boxes and sidebearings from analytical cubic Bezier extrema rather than solely from on-curve control points.
* Converting cubic outlines to TrueType quadratic splines and rounding coordinates to integers shifts glyph bounds by up to 1.5 UPM. Keep pre-conversion synthesis targets (such as the `12 UPM` minimum total sidebearing for CJK ideographs at `wdth=70`) distinct from post-conversion verification floors (`>= 10.5 UPM`) in tests and documentation.
* Preserve upstream advance widths and outline areas at normal width (`wdth=100`) across the entire weight range.
* Condense outlines with a uniform linear centerline affine transform and horizontal scanline stem-density compensation rather than non-linear spatial warps or per-radical bounding-box scaling, which break the internal division ratio of overlapping stroke T-junctions.
* Scale standalone circular yakumono (`。`, `・`, `‧`, `．`) isotropically via `round_yakumono_scale` to preserve their 1:1 aspect ratio at `wdth=70`, while leaving handakuten rings on precomposed kana (`ぱぴぷぺぽ`, `パピプペポ`) on the uniform kana transform so they do not crowd or collide with the kana shoulder at `wght=900`.
