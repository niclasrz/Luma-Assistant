"""Prepare MLX Whisper for freezing under macOS Hardened Runtime."""

from importlib.metadata import distribution
from pathlib import Path
from shutil import copytree, ignore_patterns


def prepare_whisper(overlay: Path) -> Path:
    source = Path(str(distribution("mlx-whisper").locate_file("mlx_whisper")))
    timing = (source / "timing.py").read_text(encoding="utf-8")
    # Numba probes executable memory at import even with NUMBA_DISABLE_JIT=1.
    # Keep Apple's original timestamp algorithms and omit the two optional decorators.
    jit_lines = tuple(line for line in timing.splitlines() if "numba" in line)
    expected = (
        "import numba",
        "@numba.jit(nopython=True)",
        "@numba.jit(nopython=True, parallel=True)",
    )
    if jit_lines != expected:
        raise RuntimeError("MLX Whisper's Numba usage changed. Review the macOS packaging patch.")
    for line in expected:
        timing = timing.replace(line + "\n", "")
    destination = overlay / "mlx_whisper"
    copytree(source, destination, dirs_exist_ok=True, ignore=ignore_patterns("__pycache__"))
    (destination / "timing.py").write_text(timing, encoding="utf-8")
    return overlay
