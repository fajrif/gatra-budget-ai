PROMPT_VERSION = "chat_v1"


def build_system_prompt(provider: str) -> str:
    role_name = "model" if provider == "google-genai" else "assistant"
    return (
        f"You are a helpful {role_name}.\nAnswer clearly and concisely.\nIf you are unsure, say so."
    )
