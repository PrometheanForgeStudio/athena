"""Double-checked answers (docs/design/assistant.md, part D stage 2).

When "Double-check answers" is on in Settings → AI, the harness `RefineOutput` sends the
model back once per run to review its answer and write it again, revised. It costs at least
one more model request per turn, which is why it's off by default. A run that pauses for an
approval or a question isn't reviewed (the harness skips `DeferredToolRequests`).

The first answer stays in the history. The stream sends a `draft` event when the review
starts, and `chat.ui_messages` marks the reply's text before the review instruction as a
draft, so the UI can fold it away and show only the revised answer.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from pydantic_ai import RunContext
from pydantic_ai.capabilities import AbstractCapability
from pydantic_ai.messages import ModelRequest
from pydantic_ai.models import ModelRequestContext
from pydantic_ai_harness import RefineOutput
from pydantic_ai_harness.refine_output import ReviewRoundPart

from athena.assistant.tools import Deps

REVIEW_INSTRUCTIONS = (
    "Review your last answer against the admin's request. Look for mistakes, gaps, guesses "
    "and anything unclear. To check a fact, use a read-only tool; don't start an action or "
    "ask the admin anything during the review. Then give the complete answer again, revised "
    "(or unchanged if it was right). Leave the review itself out of the answer."
)


@dataclass(kw_only=True)
class DoubleCheck(RefineOutput[Deps]):
    """`RefineOutput` that tells the stream when a review round starts."""

    async def before_model_request(
        self, ctx: RunContext[Deps], request_context: ModelRequestContext
    ) -> ModelRequestContext:
        # The library keeps its round counter private: go by the instruction it adds.
        last = request_context.messages[-1]
        if isinstance(last, ModelRequest) and starts_review(last):
            ctx.deps.emit("draft", {})
        return request_context


def review_capabilities(enabled: bool) -> list[AbstractCapability[Any]]:
    return [DoubleCheck(rounds=1, instructions=REVIEW_INSTRUCTIONS)] if enabled else []


def starts_review(msg: ModelRequest) -> bool:
    """A request carrying the review instruction: the reply's text before it is a draft."""
    return any(isinstance(part, ReviewRoundPart) for part in msg.parts)
