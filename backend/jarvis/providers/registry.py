import os
from pathlib import Path

from jarvis.bridges.hermes import Hermes
from jarvis.providers.anthropic import AnthropicProvider
from jarvis.providers.base import ModelProvider
from jarvis.providers.openai_compatible import OpenAICompatibleProvider
from jarvis.providers.perplexity import URL as PERPLEXITY_URL
from jarvis.providers.perplexity import PerplexitySearch


def _secret(name: str) -> str:
    path = os.environ.get(name)
    return Path(path).read_text().strip() if path and Path(path).exists() else ""


def build() -> dict[str, ModelProvider]:
    """Providers that are configured. An empty key file means the provider is off."""
    providers: dict[str, ModelProvider] = {}
    if key := _secret("ANTHROPIC_API_KEY_FILE"):
        providers["anthropic"] = AnthropicProvider(key)
    if key := _secret("OPENAI_API_KEY_FILE"):
        providers["openai"] = OpenAICompatibleProvider("openai", key)
    if url := os.environ.get("LOCAL_MODEL_URL"):
        providers["local"] = OpenAICompatibleProvider("local", "not-needed", url)
    return providers


def build_search() -> PerplexitySearch | None:
    key = _secret("PERPLEXITY_API_KEY_FILE")
    return PerplexitySearch(key, os.environ.get("PERPLEXITY_URL") or PERPLEXITY_URL) if key else None


def build_hermes() -> Hermes | None:
    url = os.environ.get("HERMES_URL")
    return Hermes(url, _secret("HERMES_SERVER_KEY_FILE")) if url else None
