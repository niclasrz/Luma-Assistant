from collections.abc import Callable, Generator
from contextlib import closing
from pathlib import Path

from mlx import core, nn  # pyright: ignore[reportMissingImports]
from mlx_lm import load, stream_generate  # pyright: ignore[reportMissingImports]
from mlx_lm.tokenizer_utils import TokenizerWrapper  # pyright: ignore[reportMissingImports]

from luma.ai.backend import ChatMessage
from luma.ai.config import AIConfig
from luma.ai.context import fit_context
from luma.models import installed_model


class MLXBackend:
    """Lokales AI-Backend mit mlx-lm."""

    def __init__(self, config: AIConfig):
        self.config = config

        self.model: nn.Module | None = None
        self.tokenizer: TokenizerWrapper | None = None

    @property
    def loaded(self) -> bool:
        return self.model is not None and self.tokenizer is not None

    def _load_model(self) -> None:
        """Load the model and tokenizer on first use."""

        if self.model is not None and self.tokenizer is not None:
            return

        if self.config.local_path is not None:
            from luma.ai.custom_models import check_resources

            path = Path(self.config.local_path)
            check_resources(path, "mlx", self.config.context_tokens)
            loaded = load(str(path), return_config=False, trust_remote_code=False,
                          tokenizer_config={"local_files_only": True, "trust_remote_code": False})
        else:
            loaded = load(str(installed_model(self.config.model_name)), return_config=False)

        self.model = loaded[0]
        self.tokenizer = loaded[1]

    def generate(self, prompt: str) -> str:
        """Generate a response locally for the given prompt."""
        return "".join(self.stream_chat([{"role": "user", "content": prompt}], max_tokens=128)).strip()

    def stream_chat(
        self,
        messages: list[ChatMessage],
        *,
        max_tokens: int,
        stop_requested: Callable[[], bool] | None = None,
    ) -> Generator[str, None, None]:
        def check_cancel(_processed: int = 0, _total: int = 0) -> None:
            if stop_requested is not None and stop_requested():
                raise InterruptedError("Local response cancelled.")

        check_cancel()
        self._load_model()
        check_cancel()
        model = self.model
        tokenizer = self.tokenizer
        if model is None or tokenizer is None:
            raise RuntimeError("AI model could not be loaded.")

        def tokenize(turns: list[ChatMessage]) -> list[int]:
            return tokenizer.apply_chat_template(turns, add_generation_prompt=True)

        fitted = fit_context(
            messages, lambda turns: len(tokenize(turns)), self.config.context_tokens - max_tokens,
        )
        with closing(stream_generate(
            model, tokenizer, tokenize(fitted), max_tokens=max_tokens,
            prefill_step_size=256, prompt_progress_callback=check_cancel,
        )) as responses:
            for response in responses:
                check_cancel()
                yield response.text

    def close(self) -> None:
        self.model = None
        self.tokenizer = None
        core.clear_cache()
