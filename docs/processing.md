# Sequential image processing

Tachyron's processing package is usable without FastAPI, HTTP, a frontend, or
SQLite. This is a correctness baseline:
it does not measure benchmark timings, create workers, or compare performance.

## Reproducible example

Run these commands from the repository root in PowerShell or a POSIX shell. Use
fresh directory names when repeating the example; existing datasets/results are
deliberately preserved. The generator creates two tiny images locally:

```powershell
uv sync --locked --project apps/server --no-dev
uv run --locked --project apps/server --no-dev python -c "from pathlib import Path; from PIL import Image; p = Path('datasets/example'); p.mkdir(parents=True, exist_ok=False); Image.new('RGB', (12, 8), 'red').save(p / 'red.png'); Image.new('RGB', (8, 12), 'blue').save(p / 'blue.jpg'); Path('results').mkdir(exist_ok=True)"
uv run --locked --project apps/server --no-dev tachyron-process datasets/example --output results/example-1 --width 4 --height 3
uv run --locked --project apps/server --no-dev tachyron-process datasets/example --output results/example-2 --width 4 --height 3
```

Both invocations report two successes and zero failures. Each new output directory
contains two 4×3, mode `L` PNG files and `run.json`. Corresponding images and reports
are byte-identical with the same locked environment. `datasets/` and `results/`
are Git-ignored. The CLI also supports `python -m tachyron.cli` with the same arguments.
Use `tachyron-process --help` for the deliberately small argument surface.

Add `--operation resize-rgb-v1` to keep color instead; the same invocation then
writes two 4×3, mode `RGB` PNG files and records `"pipeline": "resize-rgb-v1"`
in `run.json`. Omitting `--operation` selects `resize-grayscale-v1`:

```powershell
uv run --locked --project apps/server --no-dev tachyron-process datasets/example --output results/example-rgb --width 4 --height 3 --operation resize-rgb-v1
```

For the fixed Gaussian Blur pipeline, use:

```powershell
uv run --locked --project apps/server --no-dev tachyron-process datasets/example --output results/example-blur --width 4 --height 3 --operation resize-gaussian-blur-v1
```

For Edge Detection, choose a size that has an interior pixel region:

```powershell
uv run --locked --project apps/server --no-dev tachyron-process datasets/example --output results/example-edges --width 8 --height 6 --operation resize-edge-detection-v1
```

The CLI emits one JSON report to stdout. Each failed input has its own stable error
code; absolute dataset paths, decoder messages, and tracebacks are excluded from
expected failure reports. Filenames are JSON-escaped. Exit codes:

| Code | Meaning                                                                         |
| ---- | ------------------------------------------------------------------------------- |
| 0    | Every manifest entry produced a complete output                                 |
| 1    | One or more inputs failed, including total image failure; see outcomes          |
| 2    | Invalid arguments/dataset/output, excessive workload, or run/report I/O failure |
| 130  | Interrupted; completed outputs remain, and no complete report is promised       |

If report publication fails, the run exits with 2 and retains completed images.
An absent `run.json` means the attempt has no complete accounting. Never interpret
the mere presence of a run directory as success. There is no resume/overwrite mode.

## Image contract

Every entry in a run uses the same versioned pipeline. `resize-grayscale-v1` is
the default and compatibility baseline:

1. Read the bounded file snapshot and verify its size and SHA256 against the manifest.
2. Accept PNG or JPEG **by content**, regardless of extension. Verify the container
   using Pillow and fully decode it; PNGs must have one leading IHDR, with no
   duplicate or conflicting headers. Reject animation/multiple frames. Permit
   `1`, `L`, `LA`, `P`, `RGB`, `RGBA`, and `CMYK`; reject 16-bit PNGs and
   higher-bit/integer/float modes before Pillow can silently reduce precision.
3. Apply EXIF orientation before resizing, including mirrored orientations.
4. Normalize through RGBA and composite onto opaque white, including palette and
   color-key transparency. Transparency is not retained in output.
5. Resize RGB to exactly `(width, height)` using `Image.Resampling.LANCZOS`.
   Upscaling is allowed. Aspect ratio may change; there is no crop, padding, or fit mode.
6. Convert to 8-bit grayscale using Pillow's ITU-R 601-2 luma conversion
   (`0.299 R + 0.587 G + 0.114 B`, with Pillow's integer rounding).
7. Encode mode `L` PNG with `optimize=False`, compression level 6, and no metadata.

`resize-rgb-v1` runs steps 1–5 unchanged, skips the luma conversion in step 6,
and encodes the resized pixels as an 8-bit mode `RGB` PNG with the same encoder
settings. It preserves the normalized color, not the original alpha channel, ICC
profile or EXIF data: transparent pixels are already composited onto white.

| Pipeline                   | Stage after the shared resize                      | Output PNG mode |
| -------------------------- | -------------------------------------------------- | --------------- |
| `resize-grayscale-v1`      | ITU-R 601-2 luma conversion                        | `L`             |
| `resize-rgb-v1`            | None                                               | `RGB`           |
| `resize-gaussian-blur-v1`  | Pillow Gaussian blur, radius 2.0 output pixels     | `RGB`           |
| `resize-edge-detection-v1` | Existing luma conversion, then Pillow `FIND_EDGES` | `L`             |

Gaussian Blur applies steps 1–5 first, then filters the resized RGB channels
independently with `PIL.ImageFilter.GaussianBlur(radius=2.0)`. The radius is the
Gaussian standard deviation on both axes in output pixels. In locked Pillow
13.0.0, the approximation uses three extended box passes horizontally followed
by three vertically. Each pass repeats edge samples outside the image and
rounds back to 8-bit channel values. A singleton axis therefore contributes no
blur along that axis. The final PNG has the requested dimensions and uses the
same lossless encoder settings, with no alpha or metadata.
[Pillow filter reference](https://pillow.readthedocs.io/en/stable/reference/ImageFilter.html#PIL.ImageFilter.GaussianBlur) ·
[Pinned boundary and rounding implementation](https://github.com/python-pillow/Pillow/blob/13.0.0/src/libImaging/BoxBlur.c)

Edge Detection takes the normalized, resized RGB image and converts it to
the same 8-bit `L` samples as Grayscale. In locked Pillow 13.0.0, the RGB-to-L
calculation is `(19595*R + 38470*G + 7471*B + 32768) >> 16`. The fixed
`FIND_EDGES` stage applies this kernel to each interior pixel:

```text
-1 -1 -1
-1  8 -1
-1 -1 -1
```

The scale divisor is 1 and the offset is 0. The signed integer response is
eight times the center luma minus the sum of all eight neighbors. Pillow
adds 0.5, clamps to 0–255 and truncates for mode `L`. For these integer
responses, the output is exactly the signed sum clipped to 0–255. The outer
row and column on each side are copied from the resized luma image. If either
dimension is smaller than 3, the whole resized luma image is copied.
Negative responses become zero, strong positives can saturate, and the
copied perimeter retains its luminance even on uniform input. This is a fixed
local contrast response with these boundary and polarity limits.
[Pillow's luma coefficients](https://github.com/python-pillow/Pillow/blob/13.0.0/src/libImaging/Convert.c) ·
[Pillow's kernel](https://github.com/python-pillow/Pillow/blob/13.0.0/src/PIL/ImageFilter.py#L300-L306) ·
[Pillow's clipping and border implementation](https://github.com/python-pillow/Pillow/blob/13.0.0/src/libImaging/Filter.c)

The pipeline is part of each run's identity. `run.json`, benchmark contexts and
operational receipts record it in their `pipeline` field, beside an unchanged
`width`/`height`/`output_format` configuration, so historical grayscale records
and context digests keep their exact form. Python callers select RGB with
`RgbTransformConfig(width, height)` and blur with
`GaussianBlurTransformConfig(width, height)`. Use
`EdgeDetectionTransformConfig(width, height)` for Edge Detection.
`TransformConfig` defaults to grayscale.

EXIF, ICC profiles, gamma, DPI, text, and other input metadata are discarded.
ICC color management and linear-light resampling are not performed: the pipeline
uses Pillow's normal encoded color conversions, including CMYK to RGB. This is a
fixed processing contract, not an archival or color-proofing workflow.

The [Pillow image reference](https://pillow.readthedocs.io/en/stable/reference/Image.html)
and [EXIF transpose reference](https://pillow.readthedocs.io/en/stable/reference/ImageOps.html#PIL.ImageOps.exif_transpose)
describe these operations. Output content is deterministic for identical input,
configuration, and software environment. Cross-version/platform codec changes may
affect bytes or pixels; use the locked Pillow version and compare decoded content
when investigating parity. Do not assume JPEG input bytes should equal PNG output.

### Operation identity

| Dashboard label         | Versioned ID               | Post-resize contract                                               | Status                                               |
| ----------------------- | -------------------------- | ------------------------------------------------------------------ | ---------------------------------------------------- |
| Resize + Grayscale      | `resize-grayscale-v1`      | Existing luma conversion, mode `L`                                 | Supported and default                                |
| Resize + RGB            | `resize-rgb-v1`            | Preserve normalized color, mode `RGB`                              | Supported for local processing, Benchmark and Manual |
| Resize + Gaussian Blur  | `resize-gaussian-blur-v1`  | Fixed Pillow Gaussian blur at radius 2.0 output pixels, mode `RGB` | Supported for CLI, Benchmark API and Manual API      |
| Resize + Edge Detection | `resize-edge-detection-v1` | Grayscale conversion and fixed Pillow `FIND_EDGES`, mode `L`       | Supported for CLI, Benchmark API and Manual API      |

The dashboard can read and label saved Gaussian Blur and Edge Detection records.
Its selector offers Grayscale and RGB. A change in pixel semantics requires a new
versioned ID. Enable a new ID in API writers and readers together so a saved run
can always be displayed. Adaptive, Reuse, and the distributed preview currently
use the grayscale contract.

The dashboard labels saved benchmarks from `job.request.operation`. Server
deserialization supplies the original grayscale default for legacy saved
requests that predate the field. A missing or invalid operation in the benchmark
API response fails decoding. Manual reattachment labels the operation from the
run snapshot, or shows “Operation unavailable” if an older snapshot lacks it.

## Manifest and output ownership

Discovery recursively includes **every regular file**, including files with no
recognized extension. Non-images receive explicit per-file failures rather than
being silently omitted. Empty datasets and unsafe/unreadable/excessive trees fail
discovery before outputs exist. Directory links, file symlinks, Windows junctions,
reparse points, and non-regular files are rejected.

Entries are sorted by relative POSIX path, with compressed byte size and SHA256.
The manifest SHA256 covers the ordered entries, not the machine-specific root.
Relocating an unchanged tree therefore retains its identity. The root is resolved
from the caller's explicit directory selection; relative entry paths cannot leave
that canonical root. Traversal, absolute paths, Windows drive/stream paths, and
backslash paths and non-UTF-8 names in forged entries are rejected on every OS.

Image dimensions are recorded in successful outcomes (before orientation).
Discovery hashes compressed bytes without decoding images. During execution,
changed, removed, or unreadable entries fail individually. Newly added files do
not join an already-created manifest: rediscover explicitly to change the workload.

The caller owns dataset selection. The batch creates exactly one **new** run
directory outside the dataset, with a pre-existing parent; POSIX permissions are
0700 subject to platform semantics. It never deletes inputs, reuses existing run
directories, or overwrites destination files. Windows ACLs come from the filesystem.
Output names are full SHA256 hashes of relative input paths plus `.png`; the report
maps each input to its output. Same stems, nested paths, differing extensions, and
case variants cannot accidentally replace each other. A destination collision
fails explicitly, even if the existing file has the expected name.

Each encoded image/report is written to an exclusive temporary file, closed, then
published through an atomic, non-replacing hard link. Only that call's temporary
file is removed on failure/interruption. If the OS denies temporary-file cleanup,
a warning names the owned leftover file. Completed publications retain their output
mapping and success count; cleanup warnings do not change CLI exit codes. Original
write, collision, and interruption failures still propagate. If stdout reporting
fails, the CLI returns 2; interruption during reporting returns 130. Completed
images and any published `run.json` are retained.

This requires hard-link support, as provided
by NTFS and normal Linux filesystems. Unsupported filesystems fail visibly; there
is no unsafe rename/overwrite fallback. These guarantees cover ordinary operation
and exceptions, not power-loss durability (`fsync` is not promised).

`run.json` contains a schema/pipeline identifier, Pillow version, ordered manifest,
configuration, limits, all outcomes, and success/failure totals. It excludes absolute
paths and timings. API/UI state cannot affect processing or its accounting.

## Resource and trust boundaries

Default `ResourceLimits` are safety caps, not performance budgets:

| Resource                                      | Default cap  |
| --------------------------------------------- | ------------ |
| Candidate files                               | 1,000        |
| Individual compressed file                    | 32 MiB       |
| Aggregate compressed dataset                  | 512 MiB      |
| Image pixels before decoding                  | 16,777,216   |
| Individual input dimension                    | 16,384       |
| Output width and height                       | Each 1–4,096 |
| Aggregate requested output pixels             | 268,435,456  |
| All discovered entries, including directories | 10,000       |
| Directory depth below dataset root            | 32           |

The output pixel cap counts pixels for every pipeline. It bounds the requested raw
workload to 256 MiB for grayscale and 768 MiB for three-channel RGB, before PNG
overhead. Operational disk-headroom admission scales with the output channels.
Gaussian Blur uses the same three-channel PNG allowance, and its Benchmark and
Manual admission adds `4 × (2 × width × height + max(width, height))` bytes to the
existing per-worker host estimate. This covers Pillow's RGB result, transposed
buffer, and longest scratch row, about 128 MiB plus 16 KiB at 4096 × 4096.
Edge Detection keeps Grayscale's single-channel PNG allowance and adds one
`width × height` byte result plane to the worker estimate, up to 16 MiB per
worker. For filtered Benchmark and Manual runs, admission uses the configured
input-pixel cap when input headers cannot be fully profiled. These host
observations are estimates. Direct sequential uses the existing
per-image and aggregate pixel caps and processes one image at a time.
Limits are checked before relevant reads/decodes/output
creation; the sequential runner processes one image at a time. Full compressed snapshots and
several bounded image buffers are held in memory, so this is not a streaming
decoder or an exact RSS quota. Python callers may explicitly supply another
validated `ResourceLimits`; the CLI uses defaults, and reports record the limits.

Pillow decompression-bomb warnings/errors also fail the input. Other decoder
warnings fail closed. The processor does not disable Pillow's limits, enable
truncated-image loading, or modify global decoder settings. Warnings are scoped to
the decode call; this synchronous implementation is not a thread-isolation boundary.

Use local directories controlled by the invoking user. Path-component checks,
no-follow/non-blocking open flags where available, descriptor identity checks,
bounded reads, and content hashes detect unsafe links and observed input edits.
Filesystem protections assume a trusted local operator. A hostile process with
access to the same directories can still rename ancestors or change permissions.
Use the [local API's registered dataset boundary](api.md#local-request-boundary)
for browser or native HTTP clients. The processing module performs local image
and filesystem work.

## Python usage and module ownership

```python
from pathlib import Path

from tachyron.processing import TransformConfig, build_manifest, run_sequential

manifest = build_manifest(Path("datasets/example"))
result = run_sequential(manifest, Path("results/python-run"), TransformConfig(4, 3))
assert result.succeeded + result.failed == len(manifest.entries)
```

- `processing/models.py`: immutable configuration, safety limits, manifests, outcomes.
- `processing/dataset.py`: bounded discovery, hashing, path and input revalidation.
- `processing/processor.py`: top-level picklable `process_image` and exclusive writes.
- `processing/__init__.py`: shared run preparation/publication and sequential execution.
- `cli.py`: argument parsing, JSON presentation, exit codes, interruption reporting.

No processing module imports FastAPI or persistence. Process-pool ownership is
implemented separately in [parallel workers](workers.md), using the same image
callable and shared run boundaries. Higher-level callers add
[benchmark scheduling and measurements](benchmarking.md) or
[operational execution and receipts](local-execution.md).
