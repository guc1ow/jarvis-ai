from collections.abc import AsyncIterator
from dataclasses import dataclass
from typing import Protocol


@dataclass(frozen=True)
class Usage:
    input_tokens: int = 0  # full price, without the cached ones
    cached_tokens: int = 0
    cache_write_tokens: int = 0
    output_tokens: int = 0


@dataclass(frozen=True)
class Message:
    role: str  # user or assistant
    text: str


@dataclass(frozen=True)
class Request:
    model: str
    system: str
    messages: list[Message]
    max_output: int


@dataclass(frozen=True)
class TextDelta:
    text: str


@dataclass(frozen=True)
class Done:
    usage: Usage | None  # None when the provider did not report it
    outcome: str = "ok"  # ok, truncated or refused


class ProviderError(Exception):
    """code is one of rate_limited, auth, unavailable, bad_request."""

    def __init__(self, code: str, detail: str = ""):
        super().__init__(f"{code}: {detail}")
        self.code = code


class ModelProvider(Protocol):
    name: str

    def stream(self, request: Request) -> AsyncIterator[TextDelta | Done]: ...

    async def models(self) -> list[str]:
        """Model ids the provider lists. Raises ProviderError when it cannot be used."""
        ...


def code_for_status(status: int) -> str:
    if status == 429:
        return "rate_limited"
    if status in (401, 402, 403):
        return "auth"
    if status >= 500 or status == 408:
        return "unavailable"
    return "bad_request"
