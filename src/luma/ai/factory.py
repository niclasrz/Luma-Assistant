from luma.ai.backend import LocalBackend
from luma.ai.config import DEFAULT_AI_CONFIG, AIConfig


def create_backend(
    config: AIConfig = DEFAULT_AI_CONFIG,
) -> LocalBackend:
    """Erstellt das konfigurierte AI-Backend."""

    if config.backend == "mlx":
        from luma.ai.mlx_backend import MLXBackend
        return MLXBackend(config)
    if config.backend == "llama_cpp":
        from luma.ai.gguf_backend import GGUFBackend
        return GGUFBackend(config)

    raise ValueError(
        f"Unsupported AI backend: {config.backend}"
    )
