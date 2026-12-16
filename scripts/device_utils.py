"""Pick the best available torch device for XDrumer workers.

Kept in ``scripts/`` because the workers are started as plain files by the
backend. ``XDRUMER_DEVICE`` still wins when it is set, so a slow or broken GPU
can be forced back to CPU without editing code.
"""

from __future__ import annotations

import os
import platform


def pick_device(*, respect_env: bool = True) -> str:
    """Return ``mps``, ``cuda`` or ``cpu``.

    macOS gets MPS first (it is the default in the existing pipeline), then
    Windows/Linux use CUDA when a working NVIDIA driver and CUDA-enabled torch
    are installed. Any failure falls back to CPU instead of breaking a job.
    """
    if respect_env:
        override = (os.environ.get("XDRUMER_DEVICE") or "").strip()
        if override:
            return override

    try:
        import torch
    except Exception:  # noqa: BLE001
        return "cpu"

    if platform.system() == "Darwin":
        try:
            if torch.backends.mps.is_available():
                return "mps"
        except Exception:  # noqa: BLE001
            pass

    try:
        if torch.cuda.is_available():
            return "cuda"
    except Exception:  # noqa: BLE001
        pass

    return "cpu"
