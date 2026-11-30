"""Claude calls: storyboard planning, scene code generation, and code repair."""

import base64
import logging
from typing import TypeVar

import anthropic
from pydantic import BaseModel

from . import config, prompts
from .schemas import Critique, SceneCode, Storyboard

T = TypeVar("T", bound=BaseModel)

_client = anthropic.Anthropic()
log = logging.getLogger(__name__)
# Importing manim installs a root log handler at INFO, which would print every HTTP request.
logging.getLogger("httpx").setLevel(logging.WARNING)
logging.getLogger("httpx2").setLevel(logging.WARNING)


class LLMError(RuntimeError):
    pass


# USD per million tokens (input, output). Thinking tokens are billed as output.
PRICES = {
    "claude-haiku-5-5": (0.10, 0.50),
    "claude-sonnet-5-5": (2.00, 10.00),
    "claude-opus-5-5": (4.00, 20.00),
}

# Usage of every call since the last drain_usage(). Celery prefork workers run one task
# per process at a time, so a module-level list is safe; tasks drain it into their report.
_usage: list[dict] = []


def _record(response) -> None:
    u = response.usage
    _usage.append({"model": response.model, "input": u.input_tokens, "output": u.output_tokens})


def drain_usage() -> list[dict]:
    out = list(_usage)
    _usage.clear()
    return out


def summarize_usage(calls: list[dict]) -> dict:
    total = {"calls": len(calls), "input_tokens": 0, "output_tokens": 0, "cost_usd": 0.0}
    for c in calls:
        price_in, price_out = PRICES.get(c["model"], PRICES["claude-sonnet-5-5"])
        total["input_tokens"] += c["input"]
        total["output_tokens"] += c["output"]
        total["cost_usd"] += (c["input"] * price_in + c["output"] * price_out) / 1e6
    total["cost_usd"] = round(total["cost_usd"], 4)
    return total


def _parse(system: str, user: str | list, schema: type[T], model: str | None = None) -> T:
    request = dict(
        # Thinking counts toward max_tokens; streaming lets us allow a large cap without HTTP timeouts.
        max_tokens=64000,
        output_config={"effort": config.EFFORT},
        system=system,
        messages=[{"role": "user", "content": user}],
        output_format=schema,
    )
    # Cheap primary model first. It has no server-side refusal fallback, so on the
    # rare refusal we retry once on the fallback model, which does have one.
    with _client.messages.stream(model=model or config.MODEL, **request) as stream:
        response = stream.get_final_message()
    _record(response)
    if response.stop_reason == "refusal":
        log.warning("%s refused (%s); retrying on %s",
                    config.MODEL, response.stop_details, config.FALLBACK_MODEL)
        with _client.beta.messages.stream(
            model=config.FALLBACK_MODEL,
            betas=["server-side-fallback-2026-07-01"],
            fallbacks="default",
            **request,
        ) as stream:
            response = stream.get_final_message()
        _record(response)
    if response.stop_reason == "refusal":
        raise LLMError(f"model refused: {response.stop_details}")
    if response.stop_reason == "max_tokens":
        raise LLMError("output hit max_tokens before finishing")
    if response.parsed_output is None:
        raise LLMError("no structured output returned")
    return response.parsed_output


def plan_storyboard(prompt: str) -> Storyboard:
    return _parse(prompts.STORYBOARD_SYSTEM, prompt, Storyboard)


def write_scene_code(board: Storyboard, index: int, duration_s: float) -> str:
    scene = board.scenes[index]
    user = prompts.codegen_user(
        board.topic, index, len(board.scenes), scene.title, scene.narration,
        scene.visual_plan, duration_s,
    )
    return _parse(prompts.CODEGEN_SYSTEM, user, SceneCode).code


def repair_scene_code(code: str, error: str) -> str:
    return _parse(prompts.CODEGEN_SYSTEM, prompts.repair_user(code, error), SceneCode).code


def critique_frames(sheet_png: bytes, text: str) -> Critique:
    content = [
        {"type": "image", "source": {"type": "base64", "media_type": "image/png",
                                     "data": base64.standard_b64encode(sheet_png).decode()}},
        {"type": "text", "text": text},
    ]
    return _parse(prompts.CRITIC_SYSTEM, content, Critique, model=config.CRITIC_MODEL)


def visual_repair_code(code: str, feedback: str) -> str:
    return _parse(prompts.CODEGEN_SYSTEM, prompts.visual_repair_user(code, feedback), SceneCode).code
