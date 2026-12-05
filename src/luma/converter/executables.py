"""Find user-installed local tools without searching the current directory."""

import os
import sys
from pathlib import Path


def installed_executable(name: str) -> Path | None:
    filename = f"{name}.exe" if sys.platform == "win32" else name
    directories = os.get_exec_path()
    if sys.platform == "darwin":
        directories += ["/opt/homebrew/bin", "/usr/local/bin"]
    for entry in directories:
        directory = Path(entry)
        if directory.is_absolute():
            executable = directory / filename
            if executable.is_file() and os.access(executable, os.X_OK):
                return executable.resolve()
    return None
