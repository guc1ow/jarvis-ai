from collections.abc import AsyncIterator

import openai

from jarvis.providers.base import Done, ProviderError, Request, TextDelta, Usage, code_for_status


class OpenAICompatibleProvider:
    """OpenAI itself, and local servers that copy its chat API, such as LM Studio."""

    def __init__(self, name: str, api_key: str, base_url: str | None = None, **client_options):
        self.name = name
        self._local = name == "local"
        self._client = openai.AsyncOpenAI(
            api_key=api_key, base_url=base_url, max_retries=1, timeout=120, **client_options
        )

    async def stream(self, request: Request) -> AsyncIterator[TextDelta | Done]:
        model = request.model
        if self._local:
            # Hidden reasoning takes minutes on a home computer. LM Studio ignores the other switches for it.
            model, limits = await self.loaded(), {"max_tokens": request.max_output, "reasoning_effort": "none"}
        else:
            # store=False: OpenAI must not keep the conversation for its dashboard
            limits = {"max_completion_tokens": request.max_output, "store": False}
        usage, outcome = None, "ok"
        try:
            stream = await self._client.chat.completions.create(
                model=model,
                messages=[
                    {"role": "system", "content": request.system},
                    *({"role": m.role, "content": m.text} for m in request.messages),
                ],
                stream=True,
                stream_options={"include_usage": True},
                **limits,
            )
            async with stream:
                async for chunk in stream:
                    if chunk.usage:
                        details = chunk.usage.prompt_tokens_details
                        cached = (details and details.cached_tokens) or 0
                        usage = Usage(
                            chunk.usage.prompt_tokens - cached, cached, output_tokens=chunk.usage.completion_tokens
                        )
                    for choice in chunk.choices:
                        if choice.delta.content:
                            yield TextDelta(choice.delta.content)
                        if choice.delta.refusal:
                            yield TextDelta(choice.delta.refusal)
                            outcome = "refused"
                        if choice.finish_reason == "length":
                            outcome = "truncated"
                        elif choice.finish_reason == "content_filter":
                            outcome = "refused"
        except openai.APIStatusError as e:
            raise ProviderError(code_for_status(e.status_code), type(e).__name__) from e
        except openai.APIError as e:
            raise ProviderError("unavailable", type(e).__name__) from e
        yield Done(usage, outcome)

    async def loaded(self) -> str:
        """The first chat model a local server lists."""
        for model in await self.models():
            if "embed" not in model:
                return model
        raise ProviderError("unavailable", "no model loaded")

    async def models(self) -> list[str]:
        try:
            return [m.id async for m in self._client.models.list(timeout=10)]
        except openai.APIStatusError as e:
            raise ProviderError(code_for_status(e.status_code), type(e).__name__) from e
        except openai.APIError as e:
            raise ProviderError("unavailable", type(e).__name__) from e
