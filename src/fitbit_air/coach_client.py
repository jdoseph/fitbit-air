"""Anthropic SDK wrapper, injectable client protocol, ``FakeAnthropicClient`` and env resolution.

``FITBIT_AIR_COACH_CLIENT``:
- ``live`` (default, also when unset/empty): ``anthropic.Anthropic(api_key=ANTHROPIC_API_KEY)``
- ``fake``: ``FakeAnthropicClient`` -- zero network calls, no API key required
- anything else: ``CoachClientConfigError`` (HTTP 503)
"""

from __future__ import annotations

import json
import re
from dataclasses import dataclass, field
from typing import Any, Protocol

from fitbit_air import config

CLIENT_MODE_ENV = "FITBIT_AIR_COACH_CLIENT"
API_KEY_ENV = "ANTHROPIC_API_KEY"

# Markers the prompt builder (coach_service) embeds so prompts are self-describing;
# the fake client uses them to produce deterministic brief vs ask output.
TASK_BRIEF_MARKER = "## Task: morning brief"
TASK_ASK_MARKER = "## Task: answer question"
TASK_REPORT_MARKER = "## Task: period report"
REPORT_PERIOD_PREFIX = "Report period: "
TARGET_DATE_PREFIX = "Target date: "
QUESTION_OPEN = "<question>"
QUESTION_CLOSE = "</question>"

FAKE_INPUT_TOKENS = 2500
FAKE_OUTPUT_TOKENS = 450


class MessagesAPI(Protocol):
    def create(
        self,
        *,
        model: str,
        max_tokens: int,
        system: str,
        messages: list[dict[str, Any]],
    ) -> Any: ...


class CoachClient(Protocol):
    """Anything exposing ``messages.create(...)`` like ``anthropic.Anthropic``."""

    messages: MessagesAPI


class CoachClientConfigError(Exception):
    """Client cannot be constructed (missing key or unknown mode)."""

    def __init__(self, code: str, detail: str) -> None:
        super().__init__(detail)
        self.code = code
        self.detail = detail


# --- Fake client ----------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class FakeTextBlock:
    text: str
    type: str = "text"


@dataclass(frozen=True, slots=True)
class FakeUsage:
    input_tokens: int = FAKE_INPUT_TOKENS
    output_tokens: int = FAKE_OUTPUT_TOKENS
    cache_creation_input_tokens: int = 0
    cache_read_input_tokens: int = 0


@dataclass(frozen=True, slots=True)
class FakeMessage:
    content: list[FakeTextBlock]
    usage: FakeUsage
    model: str
    stop_reason: str = "end_turn"
    role: str = "assistant"
    type: str = "message"


def _user_text(messages: list[dict[str, Any]]) -> str:
    parts: list[str] = []
    for message in messages:
        content = message.get("content", "")
        if isinstance(content, str):
            parts.append(content)
        else:
            parts.extend(str(block.get("text", "")) for block in content if isinstance(block, dict))
    return "\n".join(parts)


def _target_date(prompt: str) -> str:
    match = re.search(
        rf"^{re.escape(TARGET_DATE_PREFIX)}(\d{{4}}-\d{{2}}-\d{{2}})", prompt, re.MULTILINE
    )
    return match.group(1) if match else "today"


def _question(prompt: str) -> str:
    start = prompt.rfind(QUESTION_OPEN)
    end = prompt.rfind(QUESTION_CLOSE)
    if start == -1 or end == -1 or end < start:
        return ""
    return prompt[start + len(QUESTION_OPEN) : end].strip()


class _FakeMessages:
    def __init__(self, owner: FakeAnthropicClient) -> None:
        self._owner = owner

    def create(
        self,
        *,
        model: str,
        max_tokens: int,
        system: str,
        messages: list[dict[str, Any]],
        **_: Any,
    ) -> FakeMessage:
        self._owner.calls.append(
            {"model": model, "max_tokens": max_tokens, "system": system, "messages": messages}
        )
        prompt = _user_text(messages)
        target = _target_date(prompt)
        if TASK_ASK_MARKER in prompt:
            question = _question(prompt)
            payload: dict[str, Any] = {
                "card_type": "qa",
                "title": "Coach Answer",
                "body": (
                    f'(fake coach) For {target}: you asked "{question}". Keep today\'s effort '
                    "matched to your recovery and respect any active constraints."
                ),
                "coach_note": None,
                "plan_update": None,
            }
            if "plan" in question.lower():
                payload["plan_update"] = {
                    "title": f"Adjusted plan — {target}",
                    "summary": (
                        "(fake coach) Swap intensity for 30-40 min easy Zone 2 work for the "
                        "next 3 days, then reassess recovery."
                    ),
                }
                payload["coach_note"] = f"Plan adjusted on {target} after question: {question}"
        elif TASK_REPORT_MARKER in prompt:
            match = re.search(rf"^{re.escape(REPORT_PERIOD_PREFIX)}.*$", prompt, re.MULTILINE)
            period_line = match.group(0).strip() if match else REPORT_PERIOD_PREFIX.strip()
            payload = {
                "summary": (
                    f"(fake coach) {period_line} summary: steady progress across tracked metrics; "
                    "keep training aligned with your target load and recovery."
                )
            }
        else:
            payload = {
                "card_type": "insight",
                "title": f"Morning Brief — {target}",
                "body": (
                    f"(fake coach) Morning brief for {target}: review recovery, sleep and "
                    "training load before choosing today's session."
                ),
                "coach_note": f"Fake brief generated for {target}.",
                "plan_update": None,
            }
        return FakeMessage(
            content=[FakeTextBlock(text=json.dumps(payload))],
            usage=FakeUsage(),
            model=model,
        )


@dataclass
class FakeAnthropicClient:
    """Deterministic, zero-network stand-in for ``anthropic.Anthropic``."""

    calls: list[dict[str, Any]] = field(default_factory=list)

    def __post_init__(self) -> None:
        self.messages = _FakeMessages(self)


# --- Resolution -------------------------------------------------------------------------


def resolve_client_mode() -> str:
    return config.get_str(CLIENT_MODE_ENV, "live").lower()


def make_live_client(api_key: str) -> CoachClient:
    import anthropic

    return anthropic.Anthropic(api_key=api_key)


def resolve_client_from_env() -> CoachClient:
    """Build the coach client from environment variables (never logs the key)."""
    mode = resolve_client_mode()
    if mode == "fake":
        return FakeAnthropicClient()
    if mode == "live":
        api_key = config.get_str(API_KEY_ENV)
        if not api_key:
            raise CoachClientConfigError(
                "missing_api_key",
                f"{API_KEY_ENV} is not set. Set it for live mode, or set "
                f"{CLIENT_MODE_ENV}=fake for zero-network demo output.",
            )
        return make_live_client(api_key)
    raise CoachClientConfigError(
        "invalid_client_mode",
        f"Unsupported {CLIENT_MODE_ENV} value {mode!r}; expected 'live' or 'fake'.",
    )
