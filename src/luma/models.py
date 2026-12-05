"""Install models explicitly; inference never downloads files."""

import hashlib
import json
import tarfile
import urllib.request
from collections.abc import Callable
from pathlib import Path
from tempfile import TemporaryDirectory

from luma.ai.model_catalog import BALANCED, PROFILES
from luma.paths import data_directory, model_cache_directory, resource_path

WHISPER = "mlx-community/whisper-small-mlx"
QWEN = BALANCED.mac.repo
_CHAT_MODELS = {profile.mac.repo: profile.mac for profile in PROFILES}
REVISIONS = {
    WHISPER: "45f3915923c7a79a5a5b5a7d909d39aeb0e5630e",
    **{repo: model.revision for repo, model in _CHAT_MODELS.items()},
}
_MODEL_FILES = ["*.json", "*.safetensors", "*.npz", "*.txt", "*.model", "*.tiktoken", "LICENSE*"]
WAKE_NAME = "sherpa-onnx-kws-zipformer-zh-en-3M-2025-12-20"
WAKE_SHA256 = "68447f4fbc67e70eee3a93961f36e81e98f47aef73ce7e7ca00885c6cd3616a6"
WAKE_FILES = (
    "tokens.txt",
    "encoder-epoch-13-avg-2-chunk-8-left-64.int8.onnx",
    "decoder-epoch-13-avg-2-chunk-8-left-64.onnx",
    "joiner-epoch-13-avg-2-chunk-8-left-64.int8.onnx",
)


def wake_directory() -> Path:
    candidates = [data_directory() / "models" / WAKE_NAME, resource_path("models", WAKE_NAME)]
    for directory in candidates:
        if all((directory / name).is_file() for name in WAKE_FILES):
            return directory
    raise FileNotFoundError("Wake-word model missing. Use Luma > Model Setup to install it.")


def model_complete(directory: Path, repo: str) -> bool:
    try:
        json.loads((directory / "config.json").read_text())
        weights = list(directory.glob("*.safetensors")) + list(directory.glob("weights.npz"))
        if not weights or any(not file.is_file() or file.stat().st_size == 0 for file in weights):
            return False
        for index in directory.glob("*.safetensors.index.json"):
            manifest = json.loads(index.read_text())
            if not isinstance(manifest, dict):
                return False
            weight_map = manifest.get("weight_map")
            if not isinstance(weight_map, dict) or not weight_map:
                return False
            if any(not isinstance(name, str) or Path(name).name != name for name in weight_map.values()):
                return False
            shards = {directory / name for name in weight_map.values()}
            if any(not shard.is_file() or shard.stat().st_size == 0 for shard in shards):
                return False
        if repo in _CHAT_MODELS:
            return all((directory / name).is_file() and (directory / name).stat().st_size > 0
                       for name in ("tokenizer.json", "tokenizer_config.json"))
        return True
    except (OSError, ValueError):
        return False


def installed_model(repo: str) -> Path:
    if repo not in REVISIONS:
        raise ValueError(f"Unsupported model: {repo}")
    from huggingface_hub import snapshot_download

    try:
        directory = Path(snapshot_download(
            repo, revision=REVISIONS[repo], cache_dir=model_cache_directory(chat=repo in _CHAT_MODELS), local_files_only=True,
            allow_patterns=_MODEL_FILES, token=False,
        ))
        model = _CHAT_MODELS.get(repo)
        if model_complete(directory, repo) and (
            model is None or (directory / model.file).stat().st_size == model.size
        ):
            return directory
    except (OSError, ValueError):
        pass
    raise FileNotFoundError(f"{repo} is missing. Use Luma > Model Setup to install it.")


def install_model(name: str, progress: Callable[[str], None]) -> None:
    try:
        wake_directory() if name == WAKE_NAME else installed_model(name)
        progress("Model already installed.")
        return
    except FileNotFoundError:
        pass
    if name == WAKE_NAME:
        root = data_directory() / "models"
        root.mkdir(parents=True, exist_ok=True)
        with TemporaryDirectory(dir=root) as temporary:
            archive = Path(temporary) / "wake.tar.bz2"
            url = f"https://github.com/k2-fsa/sherpa-onnx/releases/download/kws-models/{WAKE_NAME}.tar.bz2"
            digest = hashlib.sha256()
            with urllib.request.urlopen(url, timeout=60) as response, archive.open("wb") as output:
                total = int(response.headers.get("Content-Length", 0))
                received = 0
                while chunk := response.read(1024 * 1024):
                    output.write(chunk)
                    digest.update(chunk)
                    received += len(chunk)
                    progress(f"Wake word: {received // 1024} / {total // 1024} KB")
            if digest.hexdigest() != WAKE_SHA256:
                raise ValueError("Wake-word archive checksum mismatch")
            with tarfile.open(archive) as package:
                package.extractall(temporary, filter="data")
            extracted = Path(temporary) / WAKE_NAME
            if not all((extracted / file).is_file() for file in WAKE_FILES):
                raise ValueError("Incomplete wake-word model")
            destination = root / WAKE_NAME
            if destination.exists():
                for filename in WAKE_FILES:
                    (extracted / filename).replace(destination / filename)
            else:
                extracted.rename(destination)
        return

    from huggingface_hub import snapshot_download
    from tqdm.auto import tqdm

    class DownloadProgress(tqdm):
        def update(self, n=1):
            result = super().update(n)
            progress(f"{self.desc or 'Download'}: {self.n} / {self.total or '?'}")
            return result

    progress("Connecting to Hugging Face; cached files will be reused.")
    directory = snapshot_download(
        name, revision=REVISIONS[name],
        cache_dir=model_cache_directory(chat=name in _CHAT_MODELS),
        allow_patterns=_MODEL_FILES,
        tqdm_class=DownloadProgress,
        token=False,
    )
    progress("Verifying downloaded model…")
    installed_model(name)
    manifest = {}
    for file in Path(directory).iterdir():
        if file.is_file():
            with file.open("rb") as stream:
                manifest[file.name] = hashlib.file_digest(stream, "sha256").hexdigest()
    model = _CHAT_MODELS.get(name)
    if model is not None and manifest.get(model.file) != model.sha256:
        raise ValueError("Chat model checksum verification failed.")
    (data_directory() / "models" / (name.split("/")[-1] + ".sha256.json")).write_text(
        json.dumps(manifest, indent=2), encoding="utf-8",
    )
