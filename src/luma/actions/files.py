import os
import stat
import subprocess
import sys
from pathlib import Path


def is_openable(path: Path) -> bool:
    if path.is_symlink():
        return False
    mode = path.stat().st_mode
    return stat.S_ISREG(mode) or (sys.platform == "darwin" and stat.S_ISDIR(mode) and path.suffix.casefold() == ".app")


def open_file_error(file_path: Path) -> str | None:
    """Open a file with the default application of the current operating system."""
    path = file_path.absolute()
    try:
        resolved = path.resolve()
        if os.path.normcase(str(resolved)) != os.path.normcase(str(path)) or not is_openable(path):
            return f"Choose a document or application at its original path: {path}"
        access = os.R_OK | os.X_OK if path.is_dir() else os.R_OK
        if not os.access(path, access):
            return f"Permission denied: {path}"
        if sys.platform == "win32":
            os.startfile(str(path))
            return None
        result = subprocess.run(
            ["/usr/bin/open", str(path)], check=False, timeout=10, capture_output=True, text=True,
        )
    except FileNotFoundError:
        return f"File no longer exists: {path}"
    except PermissionError:
        return f"Permission denied: {path}"
    except subprocess.TimeoutExpired:
        return f"The operating system did not respond in time while opening {path}."
    except (OSError, RuntimeError) as error:
        return f"Could not open {path}: {error}"
    if result.returncode:
        detail = result.stderr.strip()
        return f"macOS could not open {path}." + (f"\n{detail}" if detail else "")
    return None


def reveal_file(file_path: Path) -> bool:
    """Select a file Luma just created in Finder or File Explorer."""
    path = file_path.absolute()
    if path.is_symlink() or not path.is_file():
        return False
    try:
        if sys.platform == "win32":
            arguments = ["explorer.exe", f"/select,{path}"]
        elif sys.platform == "darwin":
            arguments = ["/usr/bin/open", "-R", str(path)]
        else:
            arguments = ["xdg-open", str(path.parent)]
        subprocess.Popen(arguments, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    except OSError:
        return False
    return True


def open_file(file_path: Path) -> bool:
    return open_file_error(file_path) is None
