# CI Resource and Runner Planning Policy

This policy defines how `dcc-mcp` repositories allocate GitHub Actions runners across Windows, macOS, and Linux so cross-platform users stay supported without starving shared macOS or Python 3.7 capacity.

## 1. Platform Matrix by Real Host Support

| Repository Tier | Release Artifacts | Routine CI Matrix | Notes |
| --- | --- | --- | --- |
| **Core / Desktop / CLI binaries** (`dcc-mcp-core`, `dcc-mcp-desktop`, `dcc-cua`, `stagecut`, `vx`) | Windows + macOS + Linux | Linux + Windows on ordinary PRs; macOS on `main`, releases, or `ci:macos` | Native Rust/PyO3 wheels and desktop installers ship for all three OSes. |
| **Cross-platform DCC adapters** (Blender, Maya, Houdini, Nuke, Unreal, Godot, FreeCAD, OpenUSD, Reaper) | Cross-target ZIPs / `py3-none-any` wheels | Linux + Windows on ordinary PRs; macOS opt-in (`ci:macos`) | Pure-Python packaging (`assemble_mod.py`, `assemble_zip.py`) MUST run on `ubuntu-latest`, never on hosted macOS runners. |
| **Windows + macOS-only hosts** (Photoshop, After Effects, Premiere, ZBrush, CapCut) | Windows + macOS (or cross-targeted) | Linux for unit tests + Windows; macOS opt-in (`ci:macos`) | Do not require native Linux host jobs where no Linux host exists. |
| **Non-macOS hosts** (3ds Max, Katana, MotionBuilder) | Windows (and Linux where applicable) | `[ubuntu-latest, windows-latest]` only | **Do not run macOS CI at all**—not even on `push: main`. |

## 2. PR vs Main/Release macOS Gating (`ci:macos`)

- Ordinary pull requests MUST skip hosted macOS jobs by default:

  ```yaml
  (github.event_name != 'pull_request' || contains(github.event.pull_request.labels.*.name, 'ci:macos'))
  ```

- Full macOS verification runs on `push: main`, `workflow_dispatch`, `release.yml`, or PRs explicitly labeled `ci:macos`.
- When macOS Python tests run, run a single representative Python version (`3.12`) instead of repeating the full 3.8–3.13 matrix on macOS.

## 3. macOS Runner Pool Diversification

- **Never** use retired `macos-13` or `macos-14` labels.
- **Avoid** piling every workflow onto ambiguous `macos-latest`.
- **Native release builds** (`maturin`, `pyinstaller`, `pyoxidizer`, Rust binaries): pin explicitly to **`macos-15`** (deterministic Apple Silicon arm64/universal2 pool).
- **Opt-in pure-Python CI lanes**: route to **`macos-26`** to spread load across active Apple Silicon pools.
- **True `x86_64-apple-darwin` targets only**: pin **`macos-15-intel`**.

## 4. Python 3.7 Long-Term Support (through `2028-12-31`)

- **Linux**: adopt the self-maintained container image `ghcr.io/vx-org/python-3.7-builder:3.7.9` (built from verified `vx-org/python` archives) so Linux Python 3.7 lanes do not depend on `ubuntu-22.04` or `actions/setup-python`.
- **Windows**: consume SHA-256 verified portable `vx-org/python` archives via `vx` rather than heavy Windows Docker images.
- **macOS**: retain historical `vx-org/python` archives or `py37-lite` + sidecar only; do not burn routine PR macOS runners on Python 3.7.

### Rust / PyO3 Build Split (`cp37` vs `abi3-py38`)

- **Python 3.7 (`cp37`)**: dedicated native wheel build pinned to **Rust `1.95` + `pyo3 0.28` + `maturin 1.15`** (Linux via `ghcr.io/vx-org/python-3.7-builder:3.7.9`, Windows via portable `vx-org/python` archive). Keep this toolchain pinned through `2028-12-31`.
- **Python 3.8–3.14**: single **`cp38-abi3`** (`abi3-py38`) wheel per platform. Never build separate per-minor-version native Rust wheels for Python 3.8+.

## 5. Concurrency and Release Integrity

- Every pull-request workflow MUST declare `concurrency` with `cancel-in-progress: true`.
- Every release MUST verify non-empty, complete expected assets (both inside `release.yml` and via post-release integrity checks) before closing milestones or cutting a newer tag.
