"""Optional local CPU GGUF inference for Windows."""

from luma.ai.config import AIConfig
from luma.windows_models import installed_model


class GGUFBackend:
    def __init__(self, config: AIConfig):
        self.config = config
        self.model = None

    def generate(self, prompt: str) -> str:
        if self.model is None:
            try:
                from llama_cpp import Llama  # pyright: ignore[reportMissingImports]
            except ImportError as error:
                raise RuntimeError(
                    "Windows AI is optional: install .[windows-ai] before enabling Qwen."
                ) from error
            self.model = Llama(
                model_path=str(installed_model(self.config.model_name)),
                n_ctx=4096,
                n_gpu_layers=0,
                verbose=False,
            )
        result = self.model.create_chat_completion(
            messages=[{"role": "user", "content": prompt}],
            max_tokens=128,
            temperature=0.0,
        )
        choices = result.get("choices") or []
        if not choices:
            raise RuntimeError("Local AI returned no result.")
        message = choices[0].get("message") or {}
        content = message.get("content")
        if not isinstance(content, str):
            raise TypeError("Local AI returned invalid text.")
        return content.strip()
