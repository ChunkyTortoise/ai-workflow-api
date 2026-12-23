"""Claude LLM call node."""
from __future__ import annotations

import json
import re
from typing import Any

from app.services.claude_client import ClaudeClient
from app.services.template import resolve_template as _resolve_template


# Models often wrap JSON in a Markdown code fence.
_CODE_FENCE = re.compile(r"^```(?:json)?\s*(.*?)\s*```$", re.DOTALL)


def _parse_json(content: str) -> Any:
    """Return the JSON value in a model reply, or None if the reply is not JSON."""
    text = content.strip()
    fenced = _CODE_FENCE.match(text)
    try:
        return json.loads(fenced.group(1) if fenced else text)
    except json.JSONDecodeError:
        return None


class LLMNode:
    """Executes a Claude LLM call with template-resolved prompts."""

    node_type = "llm"

    def __init__(self, claude_client: ClaudeClient | None = None) -> None:
        self._client = claude_client or ClaudeClient()

    async def execute(self, config: dict[str, Any], context: dict[str, Any]) -> dict[str, Any]:
        """Execute an LLM call.

        Config keys:
            model: Claude model ID (default: claude-sonnet-4-6)
            prompt: prompt template with {step_id.key} placeholders
            system: optional system prompt
            max_tokens: optional max tokens (default: 1024)

        Returns dict with 'content', 'usage', 'model', and 'parsed' (the reply as JSON, or
        None). Raises RuntimeError if the API call failed.
        """
        prompt = _resolve_template(config.get("prompt", ""), context)
        system = config.get("system")
        if system:
            system = _resolve_template(system, context)

        model = config.get("model", "claude-sonnet-4-6")
        max_tokens = config.get("max_tokens", 1024)

        result = await self._client.complete(
            prompt=prompt,
            model=model,
            max_tokens=max_tokens,
            system=system,
        )

        # A failed API call must fail the step, not pass empty text downstream.
        if result.get("error"):
            raise RuntimeError(f"LLM call failed: {result['error']}")

        # Try to parse JSON from response for structured data
        result["parsed"] = _parse_json(result.get("content", ""))

        return result
