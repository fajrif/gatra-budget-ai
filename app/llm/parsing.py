import json

from app.schemas.chat import LLMChatOutput


def _strip_code_fence(text: str) -> str:
    stripped = text.strip()
    if not stripped.startswith("```"):
        return stripped

    lines = stripped.splitlines()
    # Drop opening fence (``` or ```json) and closing fence if present.
    if lines and lines[0].startswith("```"):
        lines = lines[1:]
    if lines and lines[-1].strip() == "```":
        lines = lines[:-1]
    return "\n".join(lines).strip()


def parse_llm_output(raw: str) -> LLMChatOutput:
    # Small tolerance for models that wrap JSON in a markdown code fence.
    text = _strip_code_fence(raw)
    return LLMChatOutput.model_validate(json.loads(text))
