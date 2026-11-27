"""Explicit single-message requests to user-configured AI providers."""

import base64
import re
import time
from collections.abc import Callable
from dataclasses import dataclass
from enum import Enum
from urllib.parse import quote

from luma.integrations.credentials import CredentialError, read_secret
from luma.integrations.http import HttpError, check_cancel, request_object


class CloudProvider(Enum):
    OPENAI = ("OpenAI", "https://api.openai.com/v1", "https://openai.com/api/pricing/")
    ANTHROPIC = ("Anthropic", "https://api.anthropic.com/v1", "https://platform.claude.com/docs/en/about-claude/pricing")

    @property
    def label(self) -> str:
        return self.value[0]

    @property
    def key_slot(self) -> str:
        return f"cloud-{self.name.lower()}"


@dataclass(frozen=True, slots=True)
class CloudConfig:
    provider: CloudProvider
    model: str

    def __post_init__(self) -> None:
        if not re.fullmatch(r"[a-zA-Z0-9][a-zA-Z0-9_.:-]{0,199}", self.model):
            raise ValueError("Enter the model ID provided by your account.")


@dataclass(frozen=True, slots=True)
class CloudReply:
    text: str
    input_tokens: int | None
    output_tokens: int | None


class CloudError(RuntimeError):
    """A cloud provider request could not be completed."""


def _headers(provider: CloudProvider) -> dict[str, str]:
    secret = read_secret(provider.key_slot)
    if not secret or not re.fullmatch(r"[!-~]{10,512}", secret):
        raise CredentialError(f"Save your {provider.label} API key in Integrations first.")
    if provider is CloudProvider.OPENAI:
        return {"Authorization": f"Bearer {secret}"}
    return {"x-api-key": secret, "anthropic-version": "2026-10-21"}


def _safe_message(error: HttpError) -> str:
    return {
        400: "The provider rejected this request. Check the selected model.",
        401: "The provider rejected your API key.",
        403: "Your account cannot access the selected model.",
        404: "The selected model could not be found for this account.",
        429: "The provider rate limit or account quota was reached. Try again later.",
    }.get(error.status, str(error))


def check_model(config: CloudConfig) -> None:
    try:
        response = request_object(
            "GET", f"{config.provider.value[1]}/models/{quote(config.model, safe='')}",
            headers=_headers(config.provider),
        )
    except HttpError as error:
        raise CloudError(_safe_message(error)) from error
    if not isinstance(response.get("id"), str):
        raise CloudError("The provider did not confirm model access.")


def _objects(value: object) -> list[dict]:
    return [item for item in value if isinstance(item, dict)] if isinstance(value, list) else []


def reply(
    config: CloudConfig, question: str, *, stop_requested: Callable[[], bool] | None = None,
) -> CloudReply:
    check_cancel(stop_requested)
    if not question.strip() or len(question) > 20_000:
        raise ValueError("Enter a message of at most 20,000 characters.")
    system = "Answer briefly in the user's language. Say when you are unsure. You have no access to Luma tools."
    if config.provider is CloudProvider.OPENAI:
        endpoint = "responses"
        body: dict[str, object] = {
            "model": config.model, "input": question, "instructions": system,
            "max_output_tokens": 512, "store": False,
        }
    else:
        endpoint = "messages"
        body = {
            "model": config.model, "messages": [{"role": "user", "content": question}],
            "system": system, "max_tokens": 512,
        }
    url = f"{config.provider.value[1]}/{endpoint}"
    headers = _headers(config.provider)
    for attempt in range(2):
        try:
            response = request_object("POST", url, headers=headers, body=body, stop_requested=stop_requested)
            break
        except HttpError as error:
            if error.status != 429 or attempt:
                raise CloudError(_safe_message(error)) from error
            for _ in range(5):
                check_cancel(stop_requested)
                time.sleep(0.2)
    else:
        raise CloudError("The provider did not accept this request.")
    return _decode_reply(config.provider, response)


def reply_to_image(
    config: CloudConfig, png: bytes, instructions: str, *, stop_requested: Callable[[], bool],
) -> CloudReply:
    check_cancel(stop_requested)
    if not png.startswith(b"\x89PNG\r\n\x1a\n") or len(png) > 4 * 1024 * 1024:
        raise ValueError("Choose a valid screenshot crop of at most 4 MiB.")
    encoded = base64.b64encode(png).decode("ascii")
    if config.provider is CloudProvider.OPENAI:
        endpoint = "responses"
        body: dict[str, object] = {
            "model": config.model, "store": False, "max_output_tokens": 300, "instructions": instructions,
            "input": [{"role": "user", "content": [
                {"type": "input_text", "text": "Explain this screenshot."},
                {"type": "input_image", "image_url": f"data:image/png;base64,{encoded}"},
            ]}],
        }
    else:
        endpoint = "messages"
        body = {
            "model": config.model, "system": instructions, "max_tokens": 300,
            "messages": [{"role": "user", "content": [
                {"type": "text", "text": "Explain this screenshot."},
                {"type": "image", "source": {"type": "base64", "media_type": "image/png", "data": encoded}},
            ]}],
        }
    try:
        url = f"{config.provider.value[1]}/{endpoint}"
        response = request_object("POST", url, headers=_headers(config.provider), body=body, stop_requested=stop_requested)
    except HttpError as error:
        raise CloudError(_safe_message(error)) from error
    return _decode_reply(config.provider, response)


def _decode_reply(provider: CloudProvider, response: dict) -> CloudReply:
    if provider is CloudProvider.OPENAI:
        blocks = [
            block for item in _objects(response.get("output")) if item.get("type") == "message"
            for block in _objects(item.get("content")) if block.get("type") == "output_text"
        ]
    else:
        blocks = [
            block for block in _objects(response.get("content")) if block.get("type") == "text"
        ]
    text = "\n".join(block["text"] for block in blocks if isinstance(block.get("text"), str)).strip()
    if not text:
        raise CloudError("The provider returned no text. Choose a compatible chat model.")
    usage = response.get("usage")
    input_tokens = usage.get("input_tokens") if isinstance(usage, dict) else None
    output_tokens = usage.get("output_tokens") if isinstance(usage, dict) else None
    return CloudReply(text, input_tokens if isinstance(input_tokens, int) else None,
                      output_tokens if isinstance(output_tokens, int) else None)
