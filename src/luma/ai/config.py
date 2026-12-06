import sys
from dataclasses import dataclass


@dataclass(frozen=True)
class AIConfig:
    """Configuration for the local language-model backend."""

    backend: str
    model_name: str
    context_tokens: int = 4096
    local_path: str | None = None


DEFAULT_AI_CONFIG = AIConfig(
    backend="llama_cpp" if sys.platform == "win32" else "mlx",
    model_name="Qwen/Qwen2.5-1.5B-Instruct-GGUF" if sys.platform == "win32" else "mlx-community/Qwen2.5-1.5B-Instruct-4bit",
    context_tokens=3072,
)
