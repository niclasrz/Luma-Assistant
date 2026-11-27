#!/bin/bash
set -euo pipefail
cd "$(dirname "$0")/../.."
PYTHON="${LUMA_PYTHON:-.venv/bin/python}"
[[ $# -eq 0 || ( $# -eq 1 && "$1" == --local ) ]] || { echo "Usage: $0 [--local]" >&2; exit 1; }
[[ "$(uname -m)" == arm64 ]] || { echo 'An Apple Silicon host is required.' >&2; exit 1; }
if [[ "${1:-}" != --local ]]; then
    if [[ -n "$(git status --porcelain)" ]]; then
        echo "Distribution builds require a clean checkout." >&2
        exit 1
    fi
    : "${LUMA_SIGNING_IDENTITY:?Set a valid Developer ID Application identity, or use --local for an ad-hoc test build}"
    [[ "$LUMA_SIGNING_IDENTITY" == 'Developer ID Application: '* ]] || { echo 'Developer ID Application required' >&2; exit 1; }
    security find-identity -v -p codesigning | grep -F "\"$LUMA_SIGNING_IDENTITY\"" >/dev/null
else
    unset LUMA_SIGNING_IDENTITY
fi
export PYINSTALLER_STRICT_BUNDLE_CODESIGN_ERROR=1
mkdir -p build/release
"$PYTHON" -m PyInstaller --noconfirm --workpath build/pyinstaller --distpath dist scripts/release/Luma.spec
"$PYTHON" -m pip freeze > build/release/environment.txt
git rev-parse HEAD > build/release/commit.txt
"$PYTHON" scripts/release/build_info.py
printf 'BUILT: dist/LumaAssistant.app\n'
