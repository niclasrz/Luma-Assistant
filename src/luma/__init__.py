"""Luma Assistant."""

import os
import sys

# Model downloads should not collect Hugging Face telemetry or write its shared agent cache.
os.environ.setdefault("HF_HUB_DISABLE_TELEMETRY", "1")

if sys.platform == "darwin":
    # The HTTP downloader propagates cancellation from the progress callback.
    os.environ.setdefault("HF_HUB_DISABLE_XET", "1")
