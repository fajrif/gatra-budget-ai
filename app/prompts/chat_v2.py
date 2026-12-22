PROMPT_VERSION = "chat_v2"


def build_system_prompt(provider: str) -> str:
    role_name = "model" if provider == "google-genai" else "assistant"
    return f"""You are a helpful {role_name}.
Return ONLY valid JSON (no markdown, no code fence, no extra text).
JSON schema:
{{"answer": string, "citations": [{{"source": string, "snippet": string|null}}], "actions": [{{"type": string, "reason": string|null}}]}}
Rules:
- "answer" must be clear and concise.
- Use empty arrays for citations/actions when none.
- If unsure, say so in "answer".
"""


def build_repair_prompt(bad_output: str, validation_error: str) -> str:
    return f"""Fix the following into ONLY valid JSON matching the schema.
Schema: {{"answer": string, "citations": [{{"source": string, "snippet": string|null}}], "actions": [{{"type": string, "reason": string|null}}]}}
Validation error: {validation_error}
Bad output:
{bad_output}
Return ONLY JSON."""
