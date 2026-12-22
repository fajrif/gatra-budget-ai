import json
import logging
from collections.abc import AsyncIterator
from datetime import UTC, datetime
from uuid import uuid4

from fastapi import APIRouter, HTTPException
from fastapi.responses import StreamingResponse

from app.core.config import settings
from app.llm.base import LLMClient
from app.llm.parsing import parse_llm_output
from app.llm.provider_gemini import GeminiClient
from app.llm.provider_openai import OpenAIClient
from app.prompts.chat_v2 import PROMPT_VERSION, build_repair_prompt, build_system_prompt
from app.schemas.chat import ChatRequest

router = APIRouter(prefix="/v1", tags=["chat"])
logger = logging.getLogger(__name__)


def sse(event: dict) -> str:
    return f"data: {json.dumps(event, ensure_ascii=False)}\n\n"


def build_messages(req: ChatRequest) -> list[dict[str, str]]:
    content = build_system_prompt(settings.llm_provider)

    messages: list[dict[str, str]] = [{"role": "system", "content": content}]
    for msg in req.history:
        messages.append({"role": msg.role, "content": msg.content})
    messages.append({"role": "user", "content": req.message})
    return messages


def get_client() -> LLMClient:
    if settings.llm_provider not in {"google-genai", "openai"}:
        raise HTTPException(
            status_code=400, detail=f"Unsupported provider: {settings.llm_provider}"
        )
    if not settings.llm_api_key:
        raise HTTPException(status_code=500, detail="LLM_API_KEY is not configured")

    if settings.llm_provider == "google-genai":
        if not settings.llm_base_url:
            raise HTTPException(status_code=500, detail="LLM_BASE_URL is not configured")
        return GeminiClient(
            api_key=settings.llm_api_key,
            base_url=settings.llm_base_url,
            timeout_seconds=settings.llm_timeout_seconds,
        )

    # else will be openai
    return OpenAIClient(
        api_key=settings.llm_api_key,
        base_url=settings.llm_base_url,
        timeout_seconds=settings.llm_timeout_seconds,
    )


@router.post("/chat")
async def chat(req: ChatRequest) -> StreamingResponse:
    request_id = str(uuid4())
    model = settings.llm_model
    client = get_client()
    messages = build_messages(req)

    async def generate() -> AsyncIterator[str]:
        yield sse(
            {
                "type": "meta",
                "request_id": request_id,
                "ts": datetime.now(UTC).isoformat(),
                "model": model,
                "prompt_version": PROMPT_VERSION,
            }
        )
        try:
            chunks: list[str] = []
            async for delta in client.generate_stream(
                messages=messages,
                model=model,
                max_output_tokens=settings.llm_max_output_tokens,
            ):
                chunks.append(delta)
                yield sse({"type": "token", "request_id": request_id, "delta": delta})
            raw = "".join(chunks)

            try:
                parsed = parse_llm_output(raw)
            except Exception as exc:
                # 1x repair retry (non-stream path sederhana: stream lalu kumpulkan)
                repair_messages = [
                    *messages,
                    {"role": "assistant", "content": raw},
                    {"role": "user", "content": build_repair_prompt(raw, str(exc))},
                ]
                repaired_chunks: list[str] = []
                async for delta in client.generate_stream(
                    messages=repair_messages,
                    model=model,
                    max_output_tokens=settings.llm_max_output_tokens,
                ):
                    repaired_chunks.append(delta)  # opsional: tidak perlu di-emit sebagai token
                parsed = parse_llm_output(
                    "".join(repaired_chunks)
                )  # kalau masih gagal -> masuk except luar

            yield sse(
                {
                    "type": "final",
                    "request_id": request_id,
                    "model": model,
                    "prompt_version": PROMPT_VERSION,
                    "data": parsed.model_dump(),
                }
            )
            yield sse({"type": "done", "request_id": request_id, "finish_reason": "stop"})
        except Exception as exc:
            logger.exception("chat_stream_error", extra={"request_id": request_id})
            yield sse({"type": "error", "request_id": request_id, "message": str(exc)})

    return StreamingResponse(generate(), media_type="text/event-stream")
