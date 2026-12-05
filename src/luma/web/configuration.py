"""Optional general web search configured by the user.

Built-in sources need no account: general results come from DuckDuckGo's
results page. Instead of that, the user can choose their own Brave Search API
key, stored in the system credential vault, or a SearXNG instance with JSON
output enabled.
"""

from __future__ import annotations

from urllib.parse import urlsplit

from luma.integrations.credentials import CredentialError, read_secret
from luma.paths import application_settings
from luma.web.providers import BraveSearch, DuckDuckGo, Provider, SearXNG

PROVIDER_KEY = "online/search_provider"
SEARXNG_KEY = "online/searxng_url"
BRAVE_SLOT = "web-search-brave"
BUILT_IN, BRAVE, SEARXNG = "built-in", "brave", "searxng"


def searxng_address(value: str) -> str:
    """Return a normalized instance address or raise ValueError."""
    address = value.strip().rstrip("/")
    parts = urlsplit(address)
    local = parts.hostname in {"localhost", "127.0.0.1", "::1"}
    if not parts.hostname or parts.username or parts.password or parts.query or parts.fragment:
        raise ValueError("Enter the address of a SearXNG instance, such as https://search.example.org.")
    if parts.scheme != "https" and not (local and parts.scheme == "http"):
        raise ValueError("Use an HTTPS address. Plain HTTP is accepted only for an instance on this computer.")
    if len(address) > 300:
        raise ValueError("Enter a shorter SearXNG address.")
    return address


def general_provider() -> Provider | None:
    """Return the general search provider. Read on a worker thread."""
    settings = application_settings()
    choice = settings.value(PROVIDER_KEY, BUILT_IN, type=str)
    if choice == BRAVE:
        try:
            key = read_secret(BRAVE_SLOT)
        except CredentialError:
            return None
        return BraveSearch(key) if key else None
    if choice == SEARXNG:
        try:
            return SearXNG(searxng_address(str(settings.value(SEARXNG_KEY, ""))))
        except ValueError:
            return None
    return DuckDuckGo()
