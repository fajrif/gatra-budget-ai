from fastapi import APIRouter

from app.schemas.chat import ChatRequest, ChatResponse

router = APIRouter(prefix="/v1", tags=["chat"])


@router.post("/chat", response_model=ChatResponse)
async def chat(_: ChatRequest) -> ChatResponse:
    # Placeholder: streaming + real LLM call comes in Day 2-4.
    return ChatResponse(
        request_id="bootstrap",
        model="not-configured",
        prompt_version="chat_v1",
        answer="Bootstrap placeholder. Implement LLM streaming in Day 2.",
    )
