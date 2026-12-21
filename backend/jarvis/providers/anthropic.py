from collections.abc import AsyncIterator

import anthropic

from jarvis.providers.base import Done, ProviderError, Request, TextDelta, Usage, code_for_status


class AnthropicProvider:
    name = "anthropic"

    def __init__(self, api_key: str, **client_options):
        self._client = anthropic.AsyncAnthropic(api_key=api_key, max_retries=1, timeout=120, **client_options)

    async def stream(self, request: Request) -> AsyncIterator[TextDelta | Done]:
        try:
            async with self._client.messages.stream(
                model=request.model,
                system=request.system,
                messages=[{"role": m.role, "content": m.text} for m in request.messages],
                max_tokens=request.max_output,
                thinking={"type": "adaptive"},
                output_config={"effort": "low"},  # chat: a quick first word matters more than long thinking
                cache_control={"type": "ephemeral"},
            ) as stream:
                async for text in stream.text_stream:
                    yield TextDelta(text)
                final = await stream.get_final_message()
        except anthropic.APIStatusError as e:
            raise ProviderError(code_for_status(e.status_code), type(e).__name__) from e
        except anthropic.APIError as e:
            raise ProviderError("unavailable", type(e).__name__) from e
        u = final.usage
        outcome = {
            "refusal": "refused",
            "max_tokens": "truncated",
            "model_context_window_exceeded": "truncated",
        }.get(final.stop_reason, "ok")
        yield Done(
            Usage(u.input_tokens, u.cache_read_input_tokens or 0, u.cache_creation_input_tokens or 0, u.output_tokens),
            outcome,
        )

    async def models(self) -> list[str]:
        try:
            return [m.id async for m in self._client.models.list(limit=100)]
        except anthropic.APIStatusError as e:
            raise ProviderError(code_for_status(e.status_code), type(e).__name__) from e
        except anthropic.APIError as e:
            raise ProviderError("unavailable", type(e).__name__) from e
