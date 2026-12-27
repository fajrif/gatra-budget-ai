"""A stand-in for the Claude API: queued streamed answers, and a record of every request.

It plugs into the real AsyncAnthropic through httpx2.MockTransport, so the SDK's own stream
parsing and error mapping are part of the test.
"""

import json
from collections.abc import Callable
from typing import Any

import httpx2
from anthropic import AsyncAnthropic


def _sse(events: list[dict[str, Any]]) -> bytes:
    return "".join(f"event: {e['type']}\ndata: {json.dumps(e)}\n\n" for e in events).encode()


def _block(
    index: int,
    block: dict[str, Any],
    deltas: list[dict[str, Any]],
    before: list[tuple[dict[str, Any], list[dict[str, Any]]]],
) -> list[dict[str, Any]]:
    """The stream events of the blocks in `before`, then of `block`, from `index` on."""
    events = []
    for i, (b, d) in enumerate([*before, (block, deltas)], start=index):
        events.append({"type": "content_block_start", "index": i, "content_block": b})
        events.extend({"type": "content_block_delta", "index": i, "delta": x} for x in d)
        events.append({"type": "content_block_stop", "index": i})
    return events


class FakeClaude:
    def __init__(self) -> None:
        # A callable answers from the request: a tool input that needs an id made meanwhile.
        self.responses: list[httpx2.Response | Callable[[httpx2.Request], httpx2.Response]] = []
        self.requests: list[httpx2.Request] = []
        self.queued = 0  # answers queued so far; the Nth has request id "req_test_N"

    def answer(self, *chunks: str, stop_reason: str = "end_turn") -> None:
        """Queue a streamed answer: a (hidden) thinking block, then text in these chunks."""
        deltas = [{"type": "text_delta", "text": c} for c in chunks]
        self._queue({"type": "text", "text": ""}, deltas, stop_reason)

    def call_tool(
        self, name: str, tool_input: dict[str, Any], tool_id: str = "toolu_1", text: str = ""
    ) -> None:
        """Queue a streamed tool call: a (hidden) thinking block, the text written before the
        call (if any), then one tool_use block."""
        block = {"type": "tool_use", "id": tool_id, "name": name, "input": {}}
        deltas = [{"type": "input_json_delta", "partial_json": json.dumps(tool_input)}]
        before = [({"type": "text", "text": ""}, [{"type": "text_delta", "text": text}])]
        self._queue(block, deltas, "tool_use", before if text else [])

    def call_tool_from(
        self, name: str, make_input: Callable[[dict[str, Any]], dict[str, Any]]
    ) -> None:
        """Queue a tool call whose input is made from the request's JSON body when it comes."""

        def respond(request: httpx2.Request) -> httpx2.Response:
            self.call_tool(name, make_input(json.loads(request.content)))
            response = self.responses.pop()  # the one call_tool just queued
            assert isinstance(response, httpx2.Response)
            return response

        self.responses.append(respond)

    def _queue(
        self,
        block: dict[str, Any],
        deltas: list[dict[str, Any]],
        stop_reason: str,
        before: list[tuple[dict[str, Any], list[dict[str, Any]]]] | None = None,
    ) -> None:
        message = {
            "id": "msg_test",
            "type": "message",
            "role": "assistant",
            "model": "claude-haiku-5-5",
            "content": [],
            "stop_reason": None,
            "stop_sequence": None,
            # Every answer uses 12 + 100 + 7 = 119 tokens that the daily quota counts.
            "usage": {
                "input_tokens": 12,
                "cache_creation_input_tokens": 100,
                "cache_read_input_tokens": 1000,
                "output_tokens": 1,
            },
        }
        thinking = {"type": "thinking", "thinking": "", "signature": ""}
        events = [
            {"type": "message_start", "message": message},
            {"type": "content_block_start", "index": 0, "content_block": thinking},
            {
                "type": "content_block_delta",
                "index": 0,
                "delta": {"type": "signature_delta", "signature": "sig-1"},
            },
            {"type": "content_block_stop", "index": 0},
            *_block(1, block, deltas, before or []),
            {
                "type": "message_delta",
                "delta": {"stop_reason": stop_reason, "stop_sequence": None},
                "usage": {"output_tokens": 7},
            },
            {"type": "message_stop"},
        ]
        self.queued += 1
        headers = {"content-type": "text/event-stream", "request-id": f"req_test_{self.queued}"}
        self.responses.append(httpx2.Response(200, headers=headers, content=_sse(events)))

    def fail(self, status_code: int, error_type: str) -> None:
        """Queue an API error, e.g. 529 overloaded_error."""
        body = {"type": "error", "error": {"type": error_type, "message": "test"}}
        self.responses.append(httpx2.Response(status_code, json=body))

    def body(self, index: int = -1) -> dict[str, Any]:
        """The JSON body of a request that was sent (the last one by default)."""
        return json.loads(self.requests[index].content)

    def betas(self, index: int = -1) -> list[str]:
        """The anthropic-beta header of a request that was sent, as a list."""
        return self.requests[index].headers.get("anthropic-beta", "").split(",")

    def client(self) -> AsyncAnthropic:
        def handle(request: httpx2.Request) -> httpx2.Response:
            self.requests.append(request)
            response = self.responses.pop(0)
            return response(request) if callable(response) else response

        http = httpx2.AsyncClient(transport=httpx2.MockTransport(handle))
        # max_retries=0: a queued error is answered once, not retried by the SDK.
        return AsyncAnthropic(api_key="test-key", http_client=http, max_retries=0)
