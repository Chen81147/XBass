#!/usr/bin/env python3
"""Print the best available torch device for the current machine.

The backend runs in its own small venv without torch, so it calls this script
with the pipeline venv to decide whether workers should use CUDA/MPS or CPU.
Only the device name is written to stdout.
"""

from __future__ import annotations

from device_utils import pick_device

print(pick_device(respect_env=False))
