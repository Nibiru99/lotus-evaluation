# Reproducing the Lotus evaluation checks

`reproduce.py` is a small, standard-library-only runner that executes the package's existing checks in a fixed order and writes a receipt. It does not install anything, does not change the package, and does not alter any evaluation or benchmark logic.

First verify the package as usual: `python -B verify_release.py`.

## Levels

| Level | What runs |
|---|---|
| `integrity` | `verify_release.py`, `samples/check_samples.py`, `socket/check_socket.py --receipt examples/host-socket-receipt.json`. Standard library only. |
| `cpu` (default) | Integrity steps, then `preflight/verify_package.py` + `preflight/preflight.py --backend cpu --dimension 512 --trials 1`, then `benchmark/verify_package.py` + `benchmark/run_benchmark.py --mode smoke --backend cpu` + `benchmark/replay_results.py` + `benchmark/summarize_results.py`. |
| `cuda` | Same as `cpu`, with `--backend cuda` for preflight and benchmark smoke (runs the compiled candidate on a supported NVIDIA GPU). |
| `windows-native` | Same as `cpu`, plus the native centre worker `app/bin/lotus-center.exe` for the three carriers (probability, wave, word64), each receipt checked with `app/runtime/check_center.py`. Windows x64 only. |

Every step is recorded as `PASSED`, `FAILED` or `SKIPPED`. A missing dependency (NumPy; threadpoolctl for the benchmark) or unavailable CUDA at level `cuda` is recorded as `SKIPPED` with the reason, not as a failure. The Windows-native centre tests are recorded as `SKIPPED` at other levels and on non-Windows or non-x64 hosts.

## Dependencies

- Python 3.11+ (use `python -B`, or set `PYTHONDONTWRITEBYTECODE=1`, so no `__pycache__` appears in the sealed package).
- `integrity` needs only the Python standard library.
- `cpu`, `cuda` and `windows-native` need NumPy and threadpoolctl. The recorded reference environment is in `benchmark/requirements-reference.txt` (`numpy==2.3.5`, `threadpoolctl==3.6.0`).
- `cuda` additionally needs a compatible NVIDIA driver and CuPy (`cupy-cuda13x==14.2.0` in the recorded environment).

## Commands

```text
python -B reproduce.py --level integrity --out ../lotus-repro-integrity
python -B reproduce.py --level cpu --out ../lotus-repro-cpu
python -B reproduce.py --level cuda --out ../lotus-repro-cuda
python -B reproduce.py --level windows-native --out ..\lotus-repro-windows
```

`--out` must name a fresh directory outside the package; an existing path or a path inside the package is refused. Without `--out`, a timestamped `lotus-reproduce-YYYYMMDD-HHMMSS` directory is created in the current folder when that folder is outside the package, otherwise in the system temporary folder.

Exit code is 0 when every applicable step passed, and non-zero if any step failed.

## Receipt

Each run writes `<out>/reproduction-receipt.json` and `<out>/reproduction-receipt.md` with the level, overall result, environment (Python version and interpreter, OS and architecture, installed NumPy/threadpoolctl/CuPy versions, CUDA availability, git commit when run from a git checkout, manifest schema), and per step: status, command, exit code, duration in seconds and short stdout/stderr highlights. Step outputs (sample result, preflight folder, benchmark folder, replay and summary) are kept in the same `<out>` directory.

## Windows-only boundary

`app/bin/lotus-center.exe` is a native Windows x64 worker and the desktop app (`Start Lotus.cmd`, Electron) is a Windows workflow. Neither is ported to Linux or macOS. On other systems the integrity, sample, socket, preflight and benchmark checks still run; the centre tests are reported as `SKIPPED`. The runner does not launch the Electron desktop app.

Smoke and preflight runs are functional checks. Their timings are not sustained-performance or energy results. Use is governed by the 30-day internal evaluation licence in `LICENSE.md`.
