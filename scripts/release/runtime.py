import os

# Whisper imports its optional timestamp JIT even when timestamps are disabled.
os.environ["NUMBA_DISABLE_JIT"] = "1"
