"""Private profiles for a bounded subset of local model formats."""

from __future__ import annotations

import importlib.util
import json
import platform
import re
import shutil
import struct
import sys
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import BinaryIO
from uuid import uuid4

import psutil
from PySide6.QtCore import QSettings

from luma.ai.config import AIConfig

PROFILES_KEY = "local_model/custom_profiles"
ACTIVE_KEY = "local_model/custom_active"
ARCHITECTURES = frozenset({"qwen2", "qwen3", "llama", "mistral", "gemma2", "gemma3_text"})
CONTEXTS = (512, 1024, 2048, 3072, 4096)
_MIB = 1024**2
_MAX_HEADER = 32 * _MIB
_FORMATS = {0: "B", 1: "b", 2: "H", 3: "h", 4: "I", 5: "i", 6: "f", 7: "?", 10: "Q", 11: "q", 12: "d"}


class CustomModelError(ValueError):
    pass


@dataclass(frozen=True, slots=True)
class ModelInfo:
    backend: str
    architecture: str
    size: int
    max_context: int


@dataclass(frozen=True, slots=True)
class CustomProfile:
    id: str
    name: str
    path: str
    backend: str
    tokens: int
    architecture: str
    size: int
    max_context: int

    @property
    def config(self) -> AIConfig:
        return AIConfig(self.backend, self.name, self.tokens, self.path)

    @classmethod
    def create(cls, name: str, path: Path) -> CustomProfile:
        path = path.resolve(strict=True)
        info = inspect_model(path)
        context = min(2048, info.max_context)
        return cls(uuid4().hex, name.strip()[:80] or path.stem, str(path), info.backend, context,
                   info.architecture, info.size, info.max_context)


def read_profiles(settings: QSettings) -> dict[str, CustomProfile]:
    value = str(settings.value(PROFILES_KEY, "[]", type=str))
    result = {}
    try:
        items = json.loads(value)
        for item in items[:64] if isinstance(items, list) else ():
            if not isinstance(item, dict):
                continue
            try:
                profile = CustomProfile(**item)
                if (re.fullmatch(r"[0-9a-f]{32}", profile.id) and isinstance(profile.name, str)
                        and Path(profile.path).is_absolute() and profile.backend in {"mlx", "llama_cpp"}
                        and type(profile.tokens) is int and type(profile.max_context) is int
                        and 512 <= profile.tokens <= min(profile.max_context, 4096)
                        and isinstance(profile.architecture, str) and type(profile.size) is int):
                    result[profile.id] = profile
            except (TypeError, ValueError):
                continue
    except (TypeError, ValueError):
        pass
    return result


def write_profiles(settings: QSettings, profiles: dict[str, CustomProfile]) -> None:
    settings.setValue(PROFILES_KEY, json.dumps([asdict(item) for item in profiles.values()], ensure_ascii=False))
    _sync(settings)


def _sync(settings: QSettings) -> None:
    settings.sync()
    if settings.status() != QSettings.Status.NoError:
        raise CustomModelError("Luma couldn't save the model profile.")


def activate(settings: QSettings, profile: CustomProfile | None) -> None:
    if profile is None:
        settings.remove(ACTIVE_KEY)
    else:
        settings.setValue(ACTIVE_KEY, profile.id)
    _sync(settings)


def active(settings: QSettings) -> CustomProfile | None:
    return read_profiles(settings).get(str(settings.value(ACTIVE_KEY, "", type=str)))


def _object(path: Path, limit: int = 4 * _MIB) -> dict:
    with path.open("rb") as stream:
        data = stream.read(limit + 1)
    if len(data) > limit:
        raise CustomModelError("The model configuration is too large.")
    value = json.loads(data)
    if not isinstance(value, dict):
        raise CustomModelError("Invalid model configuration.")
    return value


def _mlx(path: Path) -> ModelInfo:
    if sys.platform != "darwin" or platform.machine().lower() != "arm64" or importlib.util.find_spec("mlx_lm") is None:
        raise CustomModelError("MLX needs Luma's Apple silicon runtime.")
    model = _object(path / "config.json")
    tokenizer = _object(path / "tokenizer_config.json")
    protected = {"model_file", "auto_map", "trust_remote_code", "chat_template_type", "tool_parser_type",
                 "custom_modeling", "gguf_file"}
    if any(key in protected for config in (model, tokenizer) for key in config):
        raise CustomModelError("This configuration requires unsupported model or tokenizer code.")
    architecture = model.get("model_type")
    if not isinstance(architecture, str) or architecture not in ARCHITECTURES or model.get("vision_config") is not None:
        raise CustomModelError("This MLX text architecture is unsupported.")
    if not (path / "tokenizer.json").is_file() or (path / "tokenizer.json").stat().st_size > _MAX_HEADER:
        raise CustomModelError("A compatible local tokenizer.json is required.")
    dimensions = {"hidden_size": 8192, "num_hidden_layers": 96, "num_attention_heads": 128,
                  "num_key_value_heads": 128, "vocab_size": 300_000, "intermediate_size": 40_960}
    for key, limit in dimensions.items():
        value = model.get(key)
        if type(value) is not int or not 0 < value <= limit:
            raise CustomModelError(f"The model's {key} is missing or exceeds Luma's limit.")
    files = sorted(path.glob("model*.safetensors"))
    if not 1 <= len(files) <= 64:
        raise CustomModelError("The MLX directory needs complete model safetensors.")
    names = {file.name for file in files}
    if len(files) > 1 or (path / "model.safetensors.index.json").is_file():
        index = _object(path / "model.safetensors.index.json", 8 * _MIB).get("weight_map")
        if not isinstance(index, dict) or not index or set(index.values()) != names:
            raise CustomModelError("One or more of the model's weight shards are missing.")
    size = 0
    for weight in files:
        size += _safetensors_size(weight)
    context = model.get("max_position_embeddings", 2048)
    if type(context) is not int or context < 512:
        raise CustomModelError("This model does not support a 512-token context window.")
    return ModelInfo("mlx", architecture, size, min(context, 4096))


def _safetensors_size(path: Path) -> int:
    size = path.stat().st_size
    with path.open("rb") as stream:
        length, = struct.unpack("<Q", stream.read(8))
        if not 2 <= length <= min(_MAX_HEADER, size - 8):
            raise CustomModelError("A model weight file has an invalid header.")
        header = json.loads(stream.read(length))
    if not isinstance(header, dict) or not header:
        raise CustomModelError("A model weight file has an invalid header.")
    end = 0
    for name, tensor in header.items():
        if name == "__metadata__":
            continue
        offsets = tensor.get("data_offsets") if isinstance(tensor, dict) else None
        if (not isinstance(offsets, list) or len(offsets) != 2 or any(type(x) is not int for x in offsets)
                or not 0 <= offsets[0] < offsets[1] <= size - 8 - length):
            raise CustomModelError("A model weight file is incomplete.")
        end = max(end, offsets[1])
    if end == 0 or end != size - 8 - length:
        raise CustomModelError("A model weight file is incomplete.")
    return size


def _read(stream: BinaryIO, fmt: str) -> int:
    layout = struct.Struct("<" + fmt)
    value, = layout.unpack(stream.read(layout.size))
    return value


def _skip(stream: BinaryIO, amount: int) -> None:
    if amount < 0 or stream.tell() + amount > _MAX_HEADER:
        raise CustomModelError("The GGUF metadata exceeds Luma's supported size.")
    stream.seek(amount, 1)


def _string(stream: BinaryIO, *, skip: bool = False) -> str:
    length = _read(stream, "Q")
    if skip:
        _skip(stream, length)
        return ""
    if length > 512:
        raise CustomModelError("A required GGUF metadata field is too long.")
    value = stream.read(length)
    if len(value) != length:
        raise CustomModelError("The GGUF header is incomplete.")
    return value.decode()


def _gguf(path: Path) -> ModelInfo:
    if importlib.util.find_spec("llama_cpp") is None:
        raise CustomModelError("The local GGUF runtime is unavailable in this build.")
    size = path.stat().st_size
    values: dict[str, str | int] = {}
    with path.open("rb") as stream:
        if stream.read(4) != b"GGUF" or _read(stream, "I") not in (2, 3):
            raise CustomModelError("Use a little-endian GGUF version 2 or 3 model.")
        tensors, count = _read(stream, "Q"), _read(stream, "Q")
        if not 1 <= tensors <= 100_000 or not 1 <= count <= 4096:
            raise CustomModelError("The GGUF header is invalid.")
        for _ in range(count):
            key, kind = _string(stream), _read(stream, "I")
            if kind == 8:
                value = _string(stream, skip=key != "general.architecture")
                if value:
                    values[key] = value
            elif kind in _FORMATS:
                if key.endswith(".context_length") or key in {"split.count", "split.no"}:
                    values[key] = _read(stream, _FORMATS[kind])
                else:
                    _skip(stream, struct.calcsize("<" + _FORMATS[kind]))
            elif kind == 9:
                element, length = _read(stream, "I"), _read(stream, "Q")
                if element == 8 and length <= 300_000:
                    for _ in range(length):
                        _string(stream, skip=True)
                elif element in _FORMATS:
                    _skip(stream, length * struct.calcsize("<" + _FORMATS[element]))
                else:
                    raise CustomModelError("Unsupported GGUF metadata type.")
            else:
                raise CustomModelError("Unsupported GGUF metadata type.")
            if stream.tell() >= min(size, _MAX_HEADER):
                raise CustomModelError("The GGUF metadata is incomplete or too large.")
        if size - stream.tell() < 64 * 1024:
            raise CustomModelError("The GGUF contains no usable weights.")
    architecture = values.get("general.architecture")
    if not isinstance(architecture, str) or architecture not in ARCHITECTURES:
        raise CustomModelError("This GGUF text architecture is unsupported.")
    if values.get("split.count", 1) != 1 or values.get("split.no", 0) != 0:
        raise CustomModelError("Choose a single-file GGUF model.")
    context = values.get(f"{architecture}.context_length")
    if type(context) is not int or context < 512:
        raise CustomModelError("This model does not support a 512-token context window.")
    return ModelInfo("llama_cpp", architecture, size, min(context, 4096))


def inspect_model(path: Path) -> ModelInfo:
    try:
        if path.is_dir():
            return _mlx(path)
        if path.is_file() and path.suffix.casefold() == ".gguf":
            return _gguf(path)
    except (OSError, OverflowError, json.JSONDecodeError, UnicodeError, struct.error, TypeError) as error:
        raise CustomModelError("The local model is unreadable, incomplete or invalid.") from error
    raise CustomModelError("Choose a supported local GGUF file or Apple silicon MLX model directory.")


def check_resources(path: Path, backend: str, tokens: int) -> None:
    info = inspect_model(path)
    if backend != info.backend or not 512 <= tokens <= info.max_context:
        raise CustomModelError("The model changed or the selected context is unsupported.")
    memory = psutil.virtual_memory()
    required = info.size * 1.55 + (768 + tokens // 2) * _MIB
    # CPU inference uses RAM. Apple silicon's MLX shares this memory with the GPU.
    budget = min(memory.available, int(memory.total * .65))
    if required > budget:
        raise CustomModelError(
            f"This model needs about {required / 1024**3:.1f} GB available. "
            "Close other apps, lower the context, or choose smaller weights."
        )
    if shutil.disk_usage(path).free < 96 * _MIB:
        raise CustomModelError("Free some disk space before loading the model.")
