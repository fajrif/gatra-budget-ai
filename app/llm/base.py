from collections.abc import AsyncIterator
from typing import Protocol


class LLMClient(Protocol):
    def generate_stream(
        self,
        *,
        messages: list[dict[str, str]],
        model: str,
        max_output_tokens: int,
    ) -> AsyncIterator[str]:
        """Yield text deltas."""
        ...
