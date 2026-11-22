from mlx import nn
from mlx_lm import generate, load
from mlx_lm.tokenizer_utils import TokenizerWrapper

from luma.ai.config import AIConfig
from luma.models import installed_model


class MLXBackend:
    """Lokales AI-Backend mit mlx-lm."""

    def __init__(self, config: AIConfig):
        self.config = config

        self.model: nn.Module | None = None
        self.tokenizer: TokenizerWrapper | None = None

    def _load_model(self) -> None:
        """Load the model and tokenizer on first use."""

        if self.model is not None and self.tokenizer is not None:
            return

        loaded = load(
            str(installed_model(self.config.model_name)),
            return_config=False,
        )

        self.model = loaded[0]
        self.tokenizer = loaded[1]

    def generate(self, prompt: str) -> str:
        """Generate a response locally for the given prompt."""

        self._load_model()

        model = self.model
        tokenizer = self.tokenizer

        if model is None or tokenizer is None:
            raise RuntimeError(
                "AI model could not be loaded."
            )

        messages = [
            {
                "role": "user",
                "content": prompt,
            }
        ]

        formatted_prompt = tokenizer.apply_chat_template(
            messages,
            add_generation_prompt=True,
            tokenize=False,
        )

        response = generate(
            model=model,
            tokenizer=tokenizer,
            prompt=formatted_prompt,
            max_tokens=128,
            verbose=False,
        )

        return response.strip()
