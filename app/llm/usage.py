"""Tokens of Claude responses, added up over one chat turn or one sample mapping."""

from dataclasses import asdict, dataclass

from anthropic.types.beta import BetaUsage


@dataclass
class Usage:
    requests: int = 0  # model responses
    input_tokens: int = 0  # not read from or written to the cache
    cache_creation_input_tokens: int = 0
    cache_read_input_tokens: int = 0
    output_tokens: int = 0  # the hidden thinking included

    def add(self, usage: BetaUsage) -> None:
        self.requests += 1
        self.input_tokens += usage.input_tokens
        self.cache_creation_input_tokens += usage.cache_creation_input_tokens or 0
        self.cache_read_input_tokens += usage.cache_read_input_tokens or 0
        self.output_tokens += usage.output_tokens

    @property
    def counted(self) -> int:
        """What the daily quota counts. Cache reads cost a tenth of an input token and are
        left out: every round of a long conversation reads the whole history again."""
        return self.input_tokens + self.cache_creation_input_tokens + self.output_tokens

    def as_dict(self) -> dict[str, int]:
        return asdict(self)
