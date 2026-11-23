"""Pinned local model variants and the resources exposed in Model Setup."""

import sys
from dataclasses import dataclass

from luma.ai.config import AIConfig


@dataclass(frozen=True)
class ModelVariant:
    repo: str
    revision: str
    file: str
    size: int
    sha256: str


@dataclass(frozen=True)
class ModelProfile:
    name: str
    mac: ModelVariant
    windows: ModelVariant
    default_context: int
    max_context: int
    license: str

    @property
    def variant(self) -> ModelVariant:
        return self.windows if sys.platform == "win32" else self.mac

    def config(self, context: int) -> AIConfig:
        backend = "llama_cpp" if sys.platform == "win32" else "mlx"
        return AIConfig(backend, self.variant.repo, min(context, self.max_context))


LIGHT = ModelProfile(
    "Light",
    ModelVariant(
        "mlx-community/Qwen2.5-0.5B-Instruct-4bit", "a5339a4131f135d0fdc6a5c8b5bbed2753bbe0f3",
        "model.safetensors", 278_064_920, "ddffab9cbc7bf6dde941c6724841eeca8981fcfa81ca20ff8efff1396326d153",
    ),
    ModelVariant(
        "Qwen/Qwen2.5-0.5B-Instruct-GGUF", "9217f5db79a29953eb74d5343926648285ec7e67",
        "qwen2.5-0.5b-instruct-q4_k_m.gguf", 491_400_032, "74a4da8c9fdbcd15bd1f6d01d621410d31c6fc00986f5eb687824e7b93d7a9db",
    ),
    2048, 2048, "Apache 2.0",
)
BALANCED = ModelProfile(
    "Balanced",
    ModelVariant(
        "mlx-community/Qwen2.5-1.5B-Instruct-4bit", "8b403126fc14f14cfc99bb4cfa72ecbc129ea677",
        "model.safetensors", 868_628_559, "0979f33d1bc58afcf696d13f57977644e7b11a6f0eec3e631d8e9463d18c0717",
    ),
    ModelVariant(
        "Qwen/Qwen2.5-1.5B-Instruct-GGUF", "91cad51170dc346986eccefdc2dd33a9da36ead9",
        "qwen2.5-1.5b-instruct-q4_k_m.gguf", 1_117_320_736, "6a1a2eb6d15622bf3c96857206351ba97e1af16c30d7a74ee38970e434e9407e",
    ),
    3072, 4096, "Apache 2.0",
)
QUALITY = ModelProfile(
    "Quality",
    ModelVariant(
        "mlx-community/Qwen2.5-3B-Instruct-4bit", "4f83f8f146fdf28b512a06562b671d7af4fab457",
        "model.safetensors", 1_736_293_090, "f212cf6fb9923281a09c135e05d43a052ee5ef7121f5b1dc0b0fb2de80f97cfd",
    ),
    ModelVariant(
        "Qwen/Qwen2.5-3B-Instruct-GGUF", "7dabda4d13d513e3e842b20f0d435c732f172cbe",
        "qwen2.5-3b-instruct-q4_k_m.gguf", 2_104_932_768, "626b4a6678b86442240e33df819e00132d3ba7dddfe1cdc4fbb18e0a9615c62d",
    ),
    4096, 4096, "Qwen Research",
)
PROFILES = (LIGHT, BALANCED, QUALITY)
QUALITY_MIN_RAM = 12 * 2**30
