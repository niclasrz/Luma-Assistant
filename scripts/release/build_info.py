import hashlib
import json
import subprocess
from pathlib import Path

root = Path(__file__).resolve().parents[2]
files = [root / "pyproject.toml"]
tracked_and_new = subprocess.check_output(
    ["git", "ls-files", "-co", "--exclude-standard", "-z", "--", "src/luma", "scripts/release"],
    cwd=root, text=True,
)
files.extend(root / path for path in tracked_and_new.split("\0") if path and (root / path).is_file())
manifest = {}
for file in sorted(files):
    with file.open("rb") as stream:
        manifest[str(file.relative_to(root))] = hashlib.file_digest(stream, "sha256").hexdigest()
record = {
    "commit": subprocess.check_output(["git", "rev-parse", "HEAD"], cwd=root, text=True).strip(),
    "working_tree_status": subprocess.check_output(["git", "status", "--short"], cwd=root, text=True),
    "source_sha256": manifest,
}
(root / "build/release/source-manifest.json").write_text(json.dumps(record, indent=2), encoding="utf-8")
