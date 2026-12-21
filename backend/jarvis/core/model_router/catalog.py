import tomllib
from dataclasses import dataclass
from math import ceil
from pathlib import Path

from jarvis.providers.base import Usage

CACHE_WRITE = 1.25  # Anthropic charges 25% extra for tokens it writes to the cache


@dataclass(frozen=True)
class Model:
    id: str
    provider: str
    tier: str
    label: str
    input: float
    output: float
    cached: float | None = None

    def cost(self, usage: Usage) -> int:
        """Micro-dollars. A price per million tokens in dollars is a price per token in micro-dollars."""
        cached = self.input if self.cached is None else self.cached
        return ceil(
            usage.input_tokens * self.input
            + usage.cached_tokens * cached
            + usage.cache_write_tokens * self.input * CACHE_WRITE
            + usage.output_tokens * self.output
        )


def load(path: Path = Path(__file__).parents[2] / "models.toml") -> tuple[str, dict[str, Model]]:
    data = tomllib.loads(path.read_text())
    return data["price_version"], {m["id"]: Model(**m) for m in data["model"]}


PRICE_VERSION, MODELS = load()
