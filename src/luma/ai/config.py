import sys
from dataclasses import dataclass


@dataclass(frozen=True)
class AIConfig:
    """Configuration for the local language-model backend."""

    backend: str
    model_name: str
    context_tokens: int = 4096


DEFAULT_AI_CONFIG = AIConfig(
    backend="llama_cpp" if sys.platform == "win32" else "mlx",
    model_name="Qwen/Qwen2.5-3B-Instruct-GGUF" if sys.platform == "win32" else "mlx-community/Qwen2.5-3B-Instruct-4bit",
)
