"""Optional local CPU GGUF inference for Windows."""

from collections.abc import Callable, Generator
from contextlib import closing
from pathlib import Path

from luma.ai.backend import ChatMessage, LocalRuntimeUnavailableError
from luma.ai.config import AIConfig
from luma.ai.context import fit_context
from luma.windows_models import installed_model


class GGUFBackend:
    def __init__(self, config: AIConfig):
        self.config = config
        self.model = None

    @property
    def loaded(self) -> bool:
        return self.model is not None

    def generate(self, prompt: str) -> str:
        return "".join(self.stream_chat([{"role": "user", "content": prompt}], max_tokens=128)).strip()

    def stream_chat(
        self,
        messages: list[ChatMessage],
        *,
        max_tokens: int,
        stop_requested: Callable[[], bool] | None = None,
    ) -> Generator[str, None, None]:
        if stop_requested is not None and stop_requested():
            raise InterruptedError("Local response cancelled.")
        if self.model is None:
            try:
                from llama_cpp import Llama  # pyright: ignore[reportMissingImports]
            except (ImportError, OSError) as error:
                raise LocalRuntimeUnavailableError(
                    "This Windows build needs the optional local AI runtime to use chat. "
                    "See Windows local AI setup in the README."
                ) from error
            if self.config.local_path is not None:
                from luma.ai.custom_models import check_resources

                path = Path(self.config.local_path)
                check_resources(path, "llama_cpp", self.config.context_tokens)
            else:
                path = installed_model(self.config.model_name)
            self.model = Llama(
                model_path=str(path),
                n_ctx=self.config.context_tokens,
                n_gpu_layers=0,
                verbose=False,
            )
        model = self.model
        if stop_requested is not None and stop_requested():
            raise InterruptedError("Local response cancelled.")
        # Reserve room for ChatML framing in addition to the content tokens.
        fitted = fit_context(
            messages,
            lambda turns: 16 + sum(
                16 + len(model.tokenize(turn["content"].encode("utf-8"), add_bos=False, special=True))
                for turn in turns
            ),
            self.config.context_tokens - max_tokens,
        )
        with closing(model.create_chat_completion(
            messages=fitted, max_tokens=max_tokens, temperature=0.0, stream=True,
        )) as responses:
            for response in responses:
                if stop_requested is not None and stop_requested():
                    raise InterruptedError("Local response cancelled.")
                for choice in response.get("choices", []):
                    content = choice.get("delta", {}).get("content")
                    if isinstance(content, str):
                        yield content

    def close(self) -> None:
        if self.model is not None:
            self.model.close()
            self.model = None
