#!/usr/bin/env python3
"""Everything an OpenGateway key can do, one command each. Run it with --help."""

from __future__ import annotations

import sys

if sys.version_info < (3, 9):
    sys.exit("This skill needs Python 3.9 or newer.")

import argparse
import base64
import contextlib
import getpass
import json
import math
import os
import re
import shutil
import threading
import time
import traceback
from typing import Any, Optional
from urllib.parse import quote

import og_local as local
from og_http import (
    Gateway,
    NoAnswer,
    NotSent,
    Refused,
    Reply,
    Unanswered,
    multipart,
    picture_type,
    read_error,
    retry_after,
)
from og_local import MAYBE_BILLED, Stop, Target, load_media, load_text, once

LOGIN = f'{"python" if os.name == "nt" else "python3"} "{os.path.abspath(__file__)}" login'
MIB = 1024 * 1024
MAX_IMAGE, MAX_IMAGES, MAX_AUDIO = 20 * MIB, 32 * MIB, 100 * MIB
MAX_JUDGED, MAX_QUESTIONS = 8, 64  # Pictures and questions in one decision.

CHAT_MODEL = "deepseek/deepseek-v4.1-flash-eco"
# Who answers when the asked model is blocked, in this order. They come from other companies,
# because what stops one company's models seldom stops the next one's.
CHAT_FALLBACKS = ["openai/gpt-6-luna", "anthropic/claude-haiku-5-5"]
TTS_MODEL = "sionic-ai/qwen3-tts-1.7b"
STT_MODEL = "sionic-ai/qwen3-asr-1.7b"
IMAGE_MODEL = "sionic-ai/flux-3-image-klein"
VIDEO_MODEL = "minimax/MiniMax-H3"
DECIDE_MODEL, DECIDE_IMAGE_MODEL = "sionic-ai/decider-4b", "sionic-ai/jev-omni"
EMBED_MODEL = "sionic-ai/comsat-embed-ko-8b-preview"

# The catalog says 0 for models that are billed per unit, so these come from their own pages on
# opengateway.ai/models, read on this date.
PRICES_READ = "2026-12-26"
UNIT_PRICES = {
    TTS_MODEL: (10 / 1e6, "$10 per 1M characters"),
    STT_MODEL: (0.002, "$0.002 per minute of audio"),
    IMAGE_MODEL: (0.010, "$0.010 per image"),
    "sionic-ai/sensenova-u1.6": (0.030, "$0.030 per image"),
}
# A web search is billed on top of the tokens. The catalog leaves this out as well.
SEARCH_PRICES_READ = "2026-12-29"
SEARCH_PRICES = {CHAT_MODEL: "$0.007", "openai/gpt-6-luna": "$0.010"}
JOBS = {
    "chat": {"chat_completions", "responses"},
    "speak": {"audio_speech"},
    "transcribe": {"audio_transcriptions"},
    "image": {"images_generations", "images_edits"},
    "video": {"videos"},
    "decide": {"decisions"},
    "embed": {"embeddings"},
}
IMAGE_SIZES = {"landscape": "1536x1024", "square": "1024x1024", "portrait": "1024x1536"}
VIDEO_SIZES = {
    "16:9": {"480p": "832x468", "768p": "1344x756", "2K": "2560x1440"},
    "9:16": {"480p": "468x832", "768p": "756x1344", "2K": "1440x2560"},
    "1:1": {"480p": "480x480", "768p": "768x768", "2K": "1440x1440"},
    "4:3": {"480p": "640x480", "768p": "1024x768", "2K": "1920x1440"},
    "3:4": {"480p": "480x640", "768p": "768x1024", "2K": "1440x1920"},
    "21:9": {"480p": "1120x480", "768p": "1792x768", "2K": "3360x1440"},
}
# OpenGateway's pages name the search tool in two ways.
SEARCH_TOOLS = ["web_search", "web_search_preview"]
VIDEO_DONE = ("completed", "succeeded")
VIDEO_OVER = ("failed", "cancelled", "canceled", "expired")
EMBED_BATCH = 128


def show(result: Any, stream: Any = None) -> None:
    print(json.dumps(result, ensure_ascii=False), file=stream or sys.stdout, flush=True)


def from_stdin() -> str:
    return sys.stdin.buffer.read().decode("utf-8-sig", "replace")


# --- prices ------------------------------------------------------------------------------


_UNIT_ENDPOINTS = frozenset(
    {"audio_speech", "audio_transcriptions", "images_generations", "images_edits", "videos"}
)
_CHAT_ENDPOINTS = frozenset({"chat_completions", "responses"})


def number(value: Any) -> float:
    try:
        return float(value)
    except (TypeError, ValueError):
        return 0.0


def _rate(value: Any) -> Optional[float]:
    """A price per unit or token, or None when it isn't known. That is not 0, which is free."""
    if value is None or isinstance(value, bool):
        return None
    if isinstance(value, str) and not value.strip():
        return None
    try:
        rate = float(value)
    except (TypeError, ValueError):
        return None
    if not math.isfinite(rate) or rate < 0:
        return None
    return 0.0 if rate == 0 else rate


def _zero_is_free(model: dict[str, Any]) -> bool:
    """Whether 0 in the catalog means free, not a placeholder for a unit-billed model."""
    if str(model.get("id") or "") in UNIT_PRICES:
        return False
    endpoints = set(model.get("endpoints") or [])
    return not endpoints or bool(endpoints - _UNIT_ENDPOINTS)


def dollars(value: float) -> str:
    return f"${value:.4f}".rstrip("0").rstrip(".") if value < 1 else f"${value:.2f}"


def plain(value: float) -> str:
    """A small amount without an exponent: 0.00002, not 2e-05."""
    return f"{value + 0.0:.8f}".rstrip("0").rstrip(".")


def price_text(model: dict[str, Any]) -> str:
    """One line on what a catalog model costs."""
    model_id = str(model.get("id") or "")
    pricing = model.get("pricing")
    pricing = pricing if isinstance(pricing, dict) else {}
    seconds = pricing.get("video_per_second")
    if isinstance(seconds, dict) and seconds:
        rates = [(size, _rate(price)) for size, price in seconds.items()]
        return ", ".join(
            f"{'unknown' if rate is None else dollars(rate)} per second at {size}"
            for size, rate in rates
        )
    prompt, completion = _rate(pricing.get("prompt")), _rate(pricing.get("completion"))
    endpoints = set(model.get("endpoints") or [])
    is_chat = bool(_CHAT_ENDPOINTS & endpoints)
    if (
        prompt
        or completion
        or (prompt is not None and _zero_is_free(model))
        or (completion is not None and is_chat)
    ):
        read = "unknown" if prompt is None else dollars(prompt * 1e6)
        made = "unknown" if completion is None else dollars(completion * 1e6)
        show_out = bool(completion) or is_chat or (completion is not None and not endpoints)
        text = f"{read} in" + (f", {made} out" if show_out else "")
        discount = pricing.get("discount_percent")
        return f"{text} per 1M tokens" + (f" ({discount}% off included)" if discount else "")
    if model_id in UNIT_PRICES:
        return f"{UNIT_PRICES[model_id][1]} (read {PRICES_READ})"
    return f"unknown here; see https://opengateway.ai/models/{model_id}"


def catalog(gateway: Gateway) -> list[dict[str, Any]]:
    if gateway.models is None:
        found = gateway.look_up("/models").get("data") or []
        gateway.models = [m for m in found if isinstance(m, dict) and m.get("id")]
    return gateway.models


def cost(
    gateway: Gateway, model: str, *, units: float = 0, size: str = "", usage: Any = None
) -> dict[str, Any]:
    """The cost as OpenGateway reports it, else worked out, else the price."""
    usage = usage if isinstance(usage, dict) else {}
    reported = _rate(usage.get("cost"))
    if reported is not None:
        return {"cost_usd": plain(reported)}
    if model in UNIT_PRICES:
        if units:
            return {"estimated_cost_usd": plain(UNIT_PRICES[model][0] * units)}
        return {"price": price_text({"id": model})}
    entry: dict[str, Any] = {"id": model}
    try:
        entry = next((m for m in catalog(gateway) if m["id"] == model), entry)
    except Stop:
        pass  # A missing price must not hide a result that was paid for.
    pricing = entry.get("pricing")
    pricing = pricing if isinstance(pricing, dict) else {}
    seconds = pricing.get("video_per_second")
    for name, rate in seconds.items() if isinstance(seconds, dict) else ():
        if size and units and name.lower() == size.lower():
            per_second = _rate(rate)
            if per_second is not None:
                return {"estimated_cost_usd": plain(per_second * units)}
    count = tokens(usage)
    tokens_in = _rate(count.get("tokens_in")) or 0.0
    tokens_out = _rate(count.get("tokens_out")) or 0.0
    if not tokens_in and not tokens_out:
        return {"price": price_text(entry)}
    prompt = _rate(pricing.get("prompt"))
    reread = _rate(pricing.get("input_cache_read"))
    completion = _rate(pricing.get("completion"))
    cached = min(_rate(count.get("tokens_cached")) or 0.0, tokens_in)
    fresh = tokens_in - cached
    cache_rate = prompt if reread is None else reread
    if (
        (fresh and prompt is None)
        or (cached and cache_rate is None)
        or (tokens_out and completion is None)
    ):
        return {"price": price_text(entry)}  # A price that is missing is not a price of 0.
    total = (
        fresh * (prompt or 0.0) + cached * (cache_rate or 0.0) + tokens_out * (completion or 0.0)
    )
    if total == 0 and not _zero_is_free(entry):
        return {"price": price_text(entry)}
    return {"estimated_cost_usd": plain(total)}


def tokens(usage: Any) -> dict[str, Any]:
    """What an answer says about its tokens, those from the model's cache included."""
    usage = usage if isinstance(usage, dict) else {}
    details = usage.get("prompt_tokens_details") or usage.get("input_tokens_details")
    found = {
        "tokens_in": usage.get("prompt_tokens", usage.get("input_tokens")),
        "tokens_cached": details.get("cached_tokens") if isinstance(details, dict) else None,
        "tokens_out": usage.get("completion_tokens", usage.get("output_tokens")),
    }
    return {name: count for name, count in found.items() if count is not None}


def about_tokens(words: str) -> int:
    """A rough count, rather too high than too low: four letters a token, or one other sign."""
    simple = sum(1 for sign in words if sign < "\x80")
    return simple // 4 + len(words) - simple + 1


def search_price(model: str) -> str:
    if model in SEARCH_PRICES:
        return f"{SEARCH_PRICES[model]} per search on top (read {SEARCH_PRICES_READ})"
    return f"a search costs extra; see https://opengateway.ai/models/{model}"


def dry_run(args: argparse.Namespace, gateway: Gateway, model: str, **about: Any) -> bool:
    if args.dry_run:
        price = cost(gateway, model, **about)
        show({"dry_run": "Nothing was sent or billed.", "model": model, **price})
    return bool(args.dry_run)


# --- chat --------------------------------------------------------------------------------


def chat(args: argparse.Namespace, gateway: Gateway) -> None:
    parts = [from_stdin() if args.prompt == "-" else args.prompt or ""]
    parts += [f"--- {os.path.basename(path)} ---\n{load_text(path)}" for path in args.file]
    prompt = "\n\n".join(part for part in parts if part.strip())
    if not prompt:
        raise Stop("Give a prompt, or --file with a text file.")
    several = compared(args)
    earlier = carry_on(args)
    images = data_urls(args.image, earlier)
    target = Target(args.out, "chat") if args.out else None
    turns = [*earlier, {"prompt": prompt, "images": images}]
    asked = [
        argparse.Namespace(**{**vars(args), "model": model, "fallback": ["none"]})
        for model in several
    ] or [args]
    lines = [line_up(each, gateway) for each in asked]
    if args.dry_run:
        show(chat_price(asked, gateway, lines, turns))
        return
    options = (args.system, args.max_tokens, args.temperature, args.effort, args.json, args.web)

    def answer(each: argparse.Namespace, line: list[str], responses: bool) -> dict[str, Any]:
        result = ask(each, gateway, turns, line, responses)
        return {**result, **keep(each, gateway, turns[-1], result)}

    def work() -> dict[str, Any]:
        if several:
            return {"answers": ask_all(answer, asked, lines)}
        return answer(args, *lines[0])

    # The list as it was asked for, so that a change in the catalog is no new request.
    who = several or [args.model, wanted_fallbacks(args)]
    request = [who, prompt, images, options, args.conversation]
    result, new = once("chat", request, work, again=args.again, keep=local.chats_kept())
    if not several:
        words = finish(result, args, gateway, new)
        give_text(words or "(The model returned no text.)", target, "md", result)
        return
    said = []
    for each, one in zip(asked, result["answers"]):
        if "error" in one:
            words = f"(No answer. {one['error']})"
        else:
            words = finish(one, each, gateway, new) or "(The model returned no text.)"
        said.append(f"## {each.model}\n\n{words}")
    if new:
        result.update(total_cost(several, result["answers"], args.web))
    give_text("\n\n".join(said), target, "md", result)


def total_cost(several: list[str], answers: list[dict[str, Any]], web: bool) -> dict[str, Any]:
    """What a comparison cost. A sum that leaves something out is never called the total."""
    costs, unpriced, unsure, fees, exact = [], [], [], 0.0, True
    for model, one in zip(several, answers):
        exact = exact and ("cost_usd" in one or "error" in one)
        if "cost_usd" in one:  # What OpenGateway reports has the searches in it.
            costs.append(number(one["cost_usd"]))
        elif "estimated_cost_usd" in one:
            costs.append(number(one["estimated_cost_usd"]))
            if web and model in SEARCH_PRICES and one.get("searches"):
                fees += one["searches"] * number(SEARCH_PRICES[model].lstrip("$"))
            elif web:
                unsure.append(model)
        elif "error" not in one or one.get("may_be_billed"):
            unpriced.append(model)
    name = "total_cost_usd" if exact else "estimated_total_cost_usd"
    result: dict[str, Any] = {}
    if costs:
        result["partial_" + name if unpriced or unsure else name] = plain(sum(costs) + fees)
    missing = left_out(unpriced, unsure)
    if fees:
        note = f"The sum includes {dollars(fees)} for web searches (prices read "
        note += f"{SEARCH_PRICES_READ}), which the single estimates leave out."
        missing["note"] = " ".join(filter(None, [note, missing.get("note")]))
    return {**result, **missing}


def left_out(unpriced: list[str], unsure: list[str]) -> dict[str, Any]:
    """Name the models whose whole cost, or whose web searches, a sum leaves out."""
    result: dict[str, Any] = {}
    notes = []
    if unpriced:
        result["unpriced_models"] = unpriced
        notes.append(f"the cost of {', '.join(unpriced)} is not known here")
    if unsure:
        result["unpriced_searches"] = unsure
        notes.append(f"the sum leaves out what web searches cost with {', '.join(unsure)}")
    if notes:
        result["note"] = f"There is no full total, because {', and '.join(notes)}."
    return result


def compared(args: argparse.Namespace) -> list[str]:
    """The models to compare, or an empty list when one is asked."""
    models = list(dict.fromkeys(args.compare))
    if models and (args.model or args.fallback):
        raise Stop("Give --compare alone, without --model or --fallback. Nothing was sent.")
    if models and not 2 <= len(models) <= 5:
        raise Stop("--compare needs two to five different models. Nothing was sent.")
    return models


def carry_on(args: argparse.Namespace) -> list[dict[str, Any]]:
    """The earlier turns; what was set in them goes into ``args``, and so does the default."""
    turns = local.read_talk(args.conversation) if args.conversation else []
    if turns:
        if args.system:
            raise Stop("--system can't change within a conversation. Nothing was sent.")
        last = turns[-1]
        args.system, args.effort = last["system"], args.effort or last["effort"]
        args.model = args.model or last["model"]
    args.model = args.model or CHAT_MODEL
    return turns


def keep(
    args: argparse.Namespace, gateway: Gateway, turn: Any, result: dict[str, Any]
) -> dict[str, Any]:
    """Keep this turn on the computer, so that it can be carried on with the model that answered."""
    words = result["text"]
    if not words or not local.chats_kept():
        return {}

    def clean(text: Optional[str]) -> Optional[str]:
        return text.replace(gateway.key, "[API key]") if text and gateway.key else text

    kept = {"prompt": clean(turn["prompt"]), "images": turn["images"], "answer": clean(words)}
    # An unknown name in an answer is no ID to ask for; then it stays with the asked model.
    model = result["model"] if result.get("instead_of") else args.model
    kept.update(model=model, system=clean(args.system), effort=args.effort)
    try:
        return {"conversation": local.keep_talk(args.conversation or "", kept)}
    except Stop as stop:
        return {"note": f"This chat can't be carried on, because it was not kept: {stop}"}


def finish(result: dict[str, Any], args: argparse.Namespace, gateway: Gateway, new: bool) -> str:
    """Take the answer out of ``result`` and add what it cost and what the user should hear."""
    usage = result.pop("usage", None)
    answer = result.pop("text")
    if new:
        notes, model = [result.get("note")], result["model"]
        result.update({**tokens(usage), **cost(gateway, model, usage=usage)})
        if result.get("instead_of"):
            prices = [cost(gateway, name).get("price") for name in (model, args.model)]
            notes.append(
                f"{args.model} could not answer, so {model} did, at {prices[0]} instead of "
                f"{prices[1]}. Tell the user."
            )
        if args.web and not result.get("searches") and not result.get("sources"):
            notes.append("Nothing shows that the model searched the web; don't call this current.")
        elif args.web and "cost_usd" not in result:
            notes.append(
                f"The estimate leaves out the web search: {search_price(model)}. For the total "
                f"see: cost {result.get('id')}"
            )
        if any(notes):
            result["note"] = " ".join(filter(None, notes))
    return answer


def ask_all(answer: Any, asked: list[argparse.Namespace], lines: list[Any]) -> list[Any]:
    """Every model's answer. One model's failure doesn't lose what the others said."""
    found: list[Any] = [None] * len(asked)

    def run(number: int) -> None:
        try:
            found[number] = answer(asked[number], *lines[number])
        except Stop as stop:
            found[number] = stop
        except Exception as exc:
            found[number] = Stop(f"Unexpected {type(exc).__name__}: {exc}", MAYBE_BILLED)

    threads = [threading.Thread(target=run, args=(n,), daemon=True) for n in range(len(asked))]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()
    if all(isinstance(one, Stop) for one in found):
        words = [f"{each.model}: {stop}" for each, stop in zip(asked, found)]
        raise Stop("No model answered.\n" + "\n".join(words), max(stop.code for stop in found))
    return [
        {
            "model": each.model,
            "error": str(one),
            **({"may_be_billed": True} if one.code == MAYBE_BILLED else {}),
        }
        if isinstance(one, Stop)
        else one
        for each, one in zip(asked, found)
    ]


def chat_price(
    asked: list[argparse.Namespace], gateway: Gateway, lines: list[Any], turns: list[Any]
) -> dict[str, Any]:
    """The answer to ``--dry-run``. Only the input can be counted before the model has answered."""
    words = (asked[0].system or "") + "".join(t["prompt"] + t.get("answer", "") for t in turns)
    count, limit, rows = about_tokens(words), asked[0].max_tokens, []
    totals: dict[str, float] = {}
    unpriced: dict[str, list[str]] = {}
    for each in asked:
        row = {"model": each.model, **cost(gateway, each.model)}
        about = {"estimated_input_cost_usd": 0, "estimated_cost_at_full_length_usd": limit}
        for name, length in about.items():
            usage = {"input_tokens": count, "output_tokens": length}
            if length is None:
                continue
            read = cost(gateway, each.model, usage=usage)
            if "estimated_cost_usd" in read:
                row["about_input_tokens"], row[name] = count, read["estimated_cost_usd"]
                totals[name] = totals.get(name, 0) + number(row[name])
            else:
                unpriced.setdefault(name, []).append(each.model)
        rows.append(row)
    spare = [{"model": model, **cost(gateway, model)} for model in lines[0][0][1:]]
    if asked[0].web:
        for row in (*rows, *spare):
            row["web_search"] = search_price(row["model"])
    notes = []
    if turns[1:]:
        notes.append("As if nothing came from the model's cache; only the answer shows that.")
    if any(turn["images"] for turn in turns):
        notes.append("The pictures are billed as input tokens too and aren't counted here.")
    missing: dict[str, Any] = {}
    if asked[1:]:
        # How often a model will search, nobody knows before it has answered.
        searching = [each.model for each in asked if each.web]
        missing = left_out(list(dict.fromkeys(sum(unpriced.values(), []))), searching)
        notes += [missing.pop("note")] if missing else []
    note = {"note": " ".join(notes)} if notes else {}
    result: dict[str, Any] = {"dry_run": "Nothing was sent or billed."}
    if len(asked) == 1:
        return {**result, **rows[0], **note, "if_blocked": spare}
    for name, total in totals.items():
        partial = name in unpriced or asked[0].web
        result[f"{'partial_' if partial else ''}total_{name}"] = plain(total)
    return {**result, "models": rows, **missing, **note}


def wanted_fallbacks(args: argparse.Namespace) -> list[str]:
    # Nobody chose the default ones, so none of them may search at a price that isn't known here.
    default = [m for m in CHAT_FALLBACKS if m in SEARCH_PRICES or not args.web]
    asked = args.fallback or default
    return [] if "none" in asked else [m for m in dict.fromkeys(asked) if m != args.model]


def line_up(args: argparse.Namespace, gateway: Gateway) -> tuple[list[str], bool]:
    """The asked model with those that may stand in for it, and whether they need /responses."""
    spare = wanted_fallbacks(args)
    try:
        serves = {
            model["id"]: set(model.get("endpoints") or [])
            for model in catalog(gateway)
            if str(model.get("status")).lower() != "retired"
        }
    except Stop:
        return [args.model, *spare], bool(args.web)
    # Asked for on the wrong endpoint, a model would be passed over though nothing blocks it.
    own = serves.get(args.model, {"chat_completions"})
    endpoint = "responses" if args.web or "chat_completions" not in own else "chat_completions"
    unfit = [model for model in spare if endpoint not in serves.get(model, ())]
    if unfit and args.fallback:
        raise Stop(
            f"{unfit[0]} can't stand in here: this key can't use it, or it isn't on /{endpoint} "
            f"like {args.model}. Nothing was sent. Pick another from models --for chat."
        )
    return [args.model, *(m for m in spare if m not in unfit)], endpoint == "responses"


def ask(
    args: argparse.Namespace,
    gateway: Gateway,
    turns: list[dict[str, Any]],
    line: list[str],
    responses: bool,
) -> dict[str, Any]:
    """The answer of the first model in ``line`` that isn't blocked.

    ``turns`` hold ``prompt``, ``images`` and, but for the last one, the ``answer``.
    Once a model was tried, OpenGateway itself goes on to the next one. What is sent again here
    was refused before any model started, so nothing is paid twice.
    """
    tools = names = SEARCH_TOOLS if args.web else [""]
    while True:
        try:
            body = chat_request(args, turns, line, responses, tools[0])
            result = read_chat(gateway.post(*body))
            break
        except Refused as exc:
            if exc.code == MAYBE_BILLED:
                raise
            no_search = bool(args.web and exc.status in (400, 422))
            no_search = no_search and bool(re.search("tool|search", exc.message, re.IGNORECASE))
            if exc.error == "unsupported_endpoint" and not responses:
                responses = True
            elif no_search and tools[1:]:
                tools = tools[1:]
            elif line[1:] and (no_search or is_blocked(exc, gateway, line[0])):
                line, tools = line[1:], names
            else:
                raise
    said = str(result.get("model") or "")
    model = who_answered(said, line) if said else line[0]
    result["model"] = model or said
    if model and model != args.model:
        result["instead_of"] = args.model
    return result


def is_blocked(exc: Refused, gateway: Gateway, model: str) -> bool:
    """Whether ``model`` was refused before it started, for a reason that another may not have."""
    if exc.code == MAYBE_BILLED:
        return False
    if exc.error == "model_not_found":  # A mistyped --model has to stay an error.
        return model == CHAT_MODEL or model in [m["id"] for m in gateway.models or []]
    if exc.error in ("model_access_denied", "unsupported_endpoint", "concurrency_limit_exceeded"):
        return True
    return exc.status == 529 and exc.error == "overloaded"


def who_answered(said: str, line: list[str]) -> str:
    """The model in ``line`` that an answer names, with or without its maker and its date."""
    name = re.sub(r"-20\d\d-?\d\d-?\d\d$", "", said.split("/")[-1])
    return next((model for model in line if name == model.split("/")[-1]), "")


def give_text(words: str, target: Optional[Target], ext: str, details: dict[str, Any]) -> None:
    """Text goes to the file that was asked for, or else to stdout with the details apart."""
    if target:
        known = target.asked if target.asked in ("md", "txt", "json", "html", "csv") else ext
        try:
            details["saved_to"] = [target.save(words.encode("utf-8"), known)]
        except Stop:
            print(words, flush=True)  # It was paid for, so it must not get lost.
            show(details, sys.stderr)
            raise
        details["characters"] = len(words)
        show(details)
        return
    print(words, flush=True)
    show(details, sys.stderr)


def data_urls(paths: list[str], earlier: Any = ()) -> list[str]:
    """Pictures as data URLs, within OpenGateway's limits for one request."""
    found = [load_media(path, ("image/",), MAX_IMAGE) for path in paths]
    before = sum(len(url) * 3 // 4 for turn in earlier for url in turn["images"])
    if before + sum(len(raw) for _, raw, _ in found) > MAX_IMAGES:
        raise Stop("All images together may be at most 32 MiB.")
    return [f"data:{mime};base64,{base64.b64encode(raw).decode()}" for _, raw, mime in found]


def chat_request(
    args: argparse.Namespace,
    turns: list[dict[str, Any]],
    line: list[str],
    responses: bool,
    search: str,
) -> tuple[str, dict[str, Any]]:
    body: dict[str, Any] = {"model": line[0], "stream": True}
    if line[1:]:
        body["extra"] = {"fallbacks": line[1:]}
    if args.temperature is not None:
        body["temperature"] = args.temperature
    if responses:
        body["input"] = []
        for turn in turns:
            parts = [{"type": "input_image", "image_url": url} for url in turn["images"]]
            parts.append({"type": "input_text", "text": turn["prompt"]})
            body["input"].append({"type": "message", "role": "user", "content": parts})
            if "answer" in turn:
                parts = [{"type": "output_text", "text": turn["answer"]}]
                body["input"].append({"type": "message", "role": "assistant", "content": parts})
        if args.system:
            body["instructions"] = args.system
        if args.max_tokens is not None:
            body["max_output_tokens"] = args.max_tokens
        if args.effort:
            body["reasoning"] = {"effort": args.effort}
        if args.json:
            body["text"] = {"format": {"type": "json_object"}}
        if search:
            # Without "required" the model may answer from memory and make up addresses.
            body.update(tools=[{"type": search}], tool_choice="required")
        return "/responses", body
    body["messages"] = [{"role": "system", "content": args.system}] if args.system else []
    for turn in turns:
        content: Any = turn["prompt"]
        if turn["images"]:
            content = [{"type": "image_url", "image_url": {"url": url}} for url in turn["images"]]
            content.append({"type": "text", "text": turn["prompt"]})
        body["messages"].append({"role": "user", "content": content})
        if "answer" in turn:
            body["messages"].append({"role": "assistant", "content": turn["answer"]})
    body["stream_options"] = {"include_usage": True}
    if args.max_tokens is not None:
        body["max_completion_tokens"] = args.max_tokens
    if args.effort:
        body["reasoning_effort"] = args.effort
    if args.json:
        body["response_format"] = {"type": "json_object"}
    return "/chat/completions", body


def read_chat(reply: Reply) -> dict[str, Any]:
    """Collect a streamed answer of either endpoint."""
    said: list[str] = []
    facts: dict[str, Any] = {}
    ended, trouble = False, "the stream ended early"
    try:
        with reply:
            for event in reply.events():
                kind = str(event.get("type") or "")
                error = event.get("error")
                if error or kind in ("error", "response.failed"):
                    error = error or (event.get("response") or {}).get("error") or event
                    trouble = error.get("message") if isinstance(error, dict) else error
                    ended = False
                    break
                if event.get("done"):
                    ended = True
                    break
                if kind.startswith("response.") or event.get("object") == "response":
                    ended = read_response_event(event, kind, said, facts) or ended
                else:
                    ended = read_chat_event(event, said, facts) or ended
    except NoAnswer as exc:
        trouble = str(exc)
    if not ended:
        message = f"The answer broke off ({str(trouble or 'the model failed')[:400]}). What was "
        message += "produced is billed, and it was not asked again. Tell the user."
        if facts.get("id"):
            message += f" cost {facts['id']} shows what it cost."
        if said:
            message += f"\nReceived so far:\n{''.join(said)}"
        raise Stop(message, MAYBE_BILLED)
    if facts.get("finish") in ("length", "max_output_tokens"):
        facts["note"] = "Cut off at the token limit; raise --max-tokens if it matters."
    return {"text": "".join(said), **facts}


def read_chat_event(event: dict[str, Any], said: list[str], facts: dict[str, Any]) -> bool:
    ended = False
    facts.update({name: event[name] for name in ("id", "model", "usage") if event.get(name)})
    for choice in event.get("choices") or []:
        part = choice.get("delta") or choice.get("message") or {}
        content = part.get("content")
        if isinstance(content, list):
            content = "".join(str(p.get("text") or "") for p in content if isinstance(p, dict))
        said.append(str(content or ""))
        if choice.get("finish_reason"):
            facts["finish"], ended = choice["finish_reason"], True
    return ended


def read_response_event(
    event: dict[str, Any], kind: str, said: list[str], facts: dict[str, Any]
) -> bool:
    if kind == "response.output_text.delta":
        said.append(str(event.get("delta") or ""))
    response = event.get("response") if kind else event
    if not isinstance(response, dict):
        return False
    facts.update({name: response[name] for name in ("id", "model", "usage") if response.get(name)})
    if kind not in ("", "response.completed", "response.incomplete"):
        return False
    facts["finish"] = response.get("status") or "completed"
    if facts["finish"] == "incomplete":
        facts["finish"] = (response.get("incomplete_details") or {}).get("reason") or "incomplete"
    texts, sources = [], []
    output = [item for item in response.get("output") or [] if isinstance(item, dict)]
    for item in output:
        for part in item.get("content") or []:
            if isinstance(part, dict) and part.get("type") == "output_text":
                texts.append(str(part.get("text") or ""))
                sources += [note.get("url") for note in part.get("annotations") or []]
    if not said:
        said += texts
    if any(sources):
        facts["sources"] = list(dict.fromkeys(filter(None, sources)))
    searches = [item for item in output if item.get("type") == "web_search_call"]
    if searches:
        facts["searches"] = len(searches)
    return True


# --- speech ------------------------------------------------------------------------------


def one_text(args: argparse.Namespace) -> str:
    if bool(args.text) == bool(args.file):
        raise Stop("Give the text, or --file with a text file.")
    text = from_stdin() if args.text == "-" else args.text or load_text(args.file)
    if not text.strip():
        raise Stop("The text is empty.")
    return text


def media(args: argparse.Namespace, target: Target, result: dict[str, Any], new: bool) -> None:
    """Report saved files; an earlier result is copied when it is now wanted elsewhere."""
    if not new and args.out:
        result["saved_to"] = [copy(path, target) for path in result["saved_to"]]
    show(result)


def copy(source: str, target: Target) -> str:
    handle, path = target.create(os.path.splitext(source)[1][1:])
    with handle, open(source, "rb") as original:
        shutil.copyfileobj(original, handle)
    return path


def speak(args: argparse.Namespace, gateway: Gateway) -> None:
    text, target = one_text(args), Target(args.out, "speech")
    if dry_run(args, gateway, args.model, units=len(text)):
        return
    asked = {"ogg": "opus"}.get(target.asked, target.asked)
    body: dict[str, Any] = {
        "model": args.model,
        "voice": args.voice or voice_for(text),
        "language": args.language,
        "input": text,
        "response_format": args.format or (asked if asked in ("wav", "flac", "opus") else "mp3"),
    }
    if args.speed != 1:
        body["speed"] = args.speed

    def work() -> dict[str, Any]:
        try:
            with gateway.post("/audio/speech", body) as reply:
                raw = b"".join(reply.chunks())
        except NoAnswer as exc:
            raise Unanswered(str(exc)) from None
        mime = local.sniff(raw)
        if not mime.startswith("audio/"):
            raise Unanswered("no audio came back")
        ext = "opus" if target.asked == "opus" else local.extension(mime, "mp3")
        return {"saved_to": [target.save(raw, ext)], "voice": body["voice"]}

    result, new = once("speak", [body], work, again=args.again)
    if new:
        result.update(cost(gateway, args.model, units=len(text)))
    media(args, target, result, new)


def voice_for(words: str) -> str:
    if re.search(r"[\uac00-\ud7a3]", words):
        return "sohee"
    if re.search(r"[\u3040-\u30ff]", words):
        return "ono_anna"
    return "vivian" if re.search(r"[\u4e00-\u9fff]", words) else "ryan"


def transcribe(args: argparse.Namespace, gateway: Gateway) -> None:
    name, raw, mime = load_media(args.audio, ("audio/", "video/"), MAX_AUDIO)
    target = Target(args.out, "transcript") if args.out else None
    if dry_run(args, gateway, args.model):
        return
    fields = {"model": args.model, "language": args.language, "prompt": args.prompt}
    fields = {key: value for key, value in fields.items() if value}

    def work() -> dict[str, Any]:
        body, kind = multipart(fields, [("file", name, raw, mime)])
        payload = gateway.post_json("/audio/transcriptions", body, kind)
        return {"text": str(payload.get("text") or "")}

    result, new = once("transcribe", [fields, raw], work, again=args.again)
    words = result.pop("text")
    if new:
        result.update(cost(gateway, args.model))
    give_text(words if words.strip() else "(No speech was recognised.)", target, "txt", result)


# --- pictures ----------------------------------------------------------------------------


def image(args: argparse.Namespace, gateway: Gateway) -> None:
    size = IMAGE_SIZES.get(args.size, args.size)
    if size != "auto" and not re.fullmatch(r"\d{2,5}x\d{2,5}", size):
        raise Stop("--size must be landscape, square, portrait, auto or WIDTHxHEIGHT.")
    sources = [load_media(path, ("image/",), MAX_IMAGE) for path in args.source]
    if sum(len(raw) for _, raw, _ in sources) > MAX_IMAGES:
        raise Stop("All images together may be at most 32 MiB.")
    target = Target(args.out, "image")
    if dry_run(args, gateway, args.model, units=args.n):
        return
    asked = {"jpg": "jpeg"}.get(target.asked, target.asked)
    fields = {
        "model": args.model,
        "prompt": args.prompt,
        "size": size,
        "n": args.n if args.n > 1 else None,
        "quality": args.quality,
        "background": args.background,
        "output_format": args.format or (asked if asked in ("png", "jpeg", "webp") else None),
    }
    fields = {key: value for key, value in fields.items() if value}

    def work() -> dict[str, Any]:
        if sources:
            body, kind = multipart(fields, [("image", *source) for source in sources])
            payload = gateway.post_json("/images/edits", body, kind)
        else:
            payload = gateway.post_json("/images/generations", fields)
        paths, trouble = [], "no picture came back"
        for item in payload.get("data") or []:
            try:
                paths.append(save_picture(gateway, item, target))
            except (NoAnswer, NotSent, ValueError, OSError, Stop) as exc:
                trouble = str(exc)
        if not paths:
            raise Unanswered(trouble)
        return {"saved_to": paths, "size": str(payload.get("size") or size)}

    # "--out cat.png" asks for what most models make anyway, so it is not another request.
    request = [{"output_format": "png", **fields}, *(raw for _, raw, _ in sources)]
    result, new = once("image", request, work, again=args.again)
    if new:
        result.update(cost(gateway, args.model, units=len(result["saved_to"])))
        if len(result["saved_to"]) < args.n:
            result["note"] = (
                f"Only {len(result['saved_to'])} of {args.n} pictures arrived. The others may have "
                "been billed too."
            )
    media(args, target, result, new)


def save_picture(gateway: Gateway, item: Any, target: Target) -> str:
    if not isinstance(item, dict):
        raise NoAnswer("a picture had an unexpected form")
    if item.get("b64_json"):
        data = str(item["b64_json"])
        raw = base64.b64decode(data.partition("base64,")[2] or data)
        return target.save(raw, picture_type(raw))
    return gateway.download(str(item.get("url") or ""), target, "png", picture=True)


# --- video -------------------------------------------------------------------------------


def video(args: argparse.Namespace, gateway: Gateway) -> None:
    if not 4 <= args.seconds <= 15:
        raise Stop("--seconds must be 4 to 15.")
    source = load_media(args.image, ("image/",), MAX_IMAGE) if args.image else None
    if dry_run(args, gateway, args.model, units=args.seconds, size=args.resolution):
        return
    fields = {
        "model": args.model,
        "prompt": args.prompt,
        "seconds": args.seconds,
        "size": VIDEO_SIZES[args.ratio][args.resolution],
    }

    def work() -> dict[str, Any]:
        if source:
            body, kind = multipart(fields, [("input_reference", *source)])
            payload = gateway.post_json("/videos", body, kind)
        else:
            payload = gateway.post_json("/videos", fields)
        if not payload.get("id"):
            raise Unanswered("it had no job ID")
        about = {"prompt": args.prompt[:200], "seconds": args.seconds, "size": fields["size"]}
        return {"job_id": str(payload["id"]), "status": payload.get("status") or "queued", **about}

    request = [fields, source[1] if source else b""]
    result, new = once("video", request, work, again=args.again)
    if new:
        result.update(cost(gateway, args.model, units=args.seconds, size=args.resolution))
    if not result.get("saved_to"):
        result["next"] = f"It renders for minutes. Fetch it with: video-status {result['job_id']}"
    show(result)


def video_status(args: argparse.Namespace, gateway: Gateway) -> None:
    known = [
        {
            "status": "no answer yet; it may have been billed",
            **(record.get("result") or {}),
            "ordered": local.ago(record["at"]),
        }
        for record in local.videos()
    ]
    if not args.job_id:
        show({"orders": known[:10]})
        return
    job_id = args.job_id.strip()
    order = next((entry for entry in known if entry.get("job_id") == job_id), {"job_id": job_id})
    target = Target(args.out, "video")
    if order.get("saved_to") and os.path.isfile(order["saved_to"][0]):
        media(args, target, order, new=False)
        return
    path = f"/videos/{quote(job_id, safe='')}"
    deadline = time.monotonic() + args.wait
    while True:
        job = read_job(gateway, path)
        status = str(job.get("status") or "unknown").lower()
        if status in VIDEO_DONE + VIDEO_OVER or time.monotonic() >= deadline:
            break
        time.sleep(min(6.0, max(0.5, deadline - time.monotonic())))
    order["status"] = status
    if status in VIDEO_OVER:
        with contextlib.suppress(Stop):  # Why the job failed matters more.
            local.update_video(job_id, over=True, status=status)
        error = job.get("error")
        reason = error.get("message") if isinstance(error, dict) else error
        raise Stop(f"The video job ended as {status}: {reason or 'no reason given'}.")
    if status in VIDEO_DONE:
        order["saved_to"] = [fetch_video(gateway, path, job, target)]
        try:
            local.update_video(job_id, status=status, saved_to=order["saved_to"])
        except Stop as stop:
            order["note"] = f"The video is saved, but the record of it is not: {stop}"
    else:
        order["progress"] = job.get("progress")
        order["next"] = "Not ready yet. Run this again in a minute; never order it again."
    show(order)


def read_job(gateway: Gateway, path: str) -> dict[str, Any]:
    """The job as OpenGateway sees it, or ``{}`` for trouble that may pass."""
    try:
        return gateway.look_up(path)
    except Refused as exc:
        if exc.status >= 500 or exc.status in (408, 425, 429):
            return {}
        raise
    except Stop:
        return {}


def fetch_video(gateway: Gateway, path: str, job: dict[str, Any], target: Target) -> str:
    places = [f"{gateway.base}{path}/content", str(job.get("url") or job.get("video_url") or "")]
    trouble = ""
    for attempt in range(3):
        time.sleep(2.0 * attempt)
        for url in filter(None, places):
            try:
                return gateway.download(url, target, "mp4")
            except (NoAnswer, NotSent) as exc:
                trouble = str(exc)
    raise Stop(
        f"The video is finished, but the download failed ({trouble}). Nothing is lost: run "
        "video-status again later. Don't order the video again."
    )


# --- judgments and vectors ---------------------------------------------------------------


def decide(args: argparse.Namespace, gateway: Gateway) -> None:
    if len(args.image) > MAX_JUDGED:
        raise Stop(f"decide takes at most {MAX_JUDGED} pictures with --image. Nothing was sent.")
    state: Any = one_text(args)
    if state.lstrip()[:1] in ("{", "["):
        try:
            state = json.loads(state)  # So that questions can point at fields.
        except ValueError:
            pass
    questions = read_questions(args)
    images, frames = data_urls(args.image), data_urls(args.frame)
    model = args.model or (DECIDE_IMAGE_MODEL if images or frames else DECIDE_MODEL)
    if dry_run(args, gateway, model):
        return
    body: dict[str, Any] = {"model": model, "state": state, "questions": questions}
    if images:
        body["images"] = images
    if frames:
        body["videos"] = [{"frames": frames, "fps": args.fps}]

    def work() -> dict[str, Any]:
        payload = gateway.post_json("/decisions", body)
        if not isinstance(payload.get("answers"), dict):
            raise Unanswered("it had no answers")
        return {"answers": payload["answers"], "model": model, "usage": payload.get("usage")}

    result, new = once("decide", [body], work, again=args.again)
    usage = result.pop("usage", None)
    for name, answer in result["answers"].items():
        if isinstance(answer, dict) and answer.get("type") == "noul":
            answer = {"probability_of_yes": answer.get("noul")}
        question = (questions.get(name) or {}).get("instructions")
        result["answers"][name] = {"question": question, **answer}
    if new:
        result.update(cost(gateway, model, usage=usage))
    show(result)


def read_questions(args: argparse.Namespace) -> dict[str, Any]:
    questions: dict[str, Any] = {}
    if args.questions:
        try:
            questions = json.loads(load_text(args.questions))
        except ValueError:
            pass
        if not questions or not isinstance(questions, dict):
            raise Stop("--questions must be a JSON file with an object of questions; see --help.")
    for kind, text in args.asked:
        question, *options = [part.strip() for part in text.split("|")]
        options = [option for option in options if option]
        entry: dict[str, Any] = {"type": kind, "instructions": question}
        if kind != "noul" and len(options) < 2:
            raise Stop(f"Give two or more options after the question: {question!r} | one | two")
        if kind == "choice":
            pairs = [option.partition(" = ") for option in options]
            entry["criteria"] = {name.strip(): about.strip() or None for name, _, about in pairs}
        elif kind == "score":
            entry["criteria"] = options
        place = len(questions) + 1
        while f"q{place}" in questions:  # The file may use such names as well.
            place += 1
        questions[f"q{place}"] = entry
    if not 1 <= len(questions) <= MAX_QUESTIONS:
        raise Stop(
            f"Ask 1 to {MAX_QUESTIONS} questions in all, with --ask, --choose, --rate or "
            "--questions."
        )
    return questions


def embed(args: argparse.Namespace, gateway: Gateway) -> None:
    texts = list(args.text)
    if args.file:
        content = load_text(args.file)
        try:
            found = json.loads(content)
        except ValueError:
            found = content.splitlines()
        texts += [str(line) for line in (found if isinstance(found, list) else [content])]
    texts = [text for text in texts if text.strip()]
    if not texts:
        raise Stop("Give texts, or --file with one text per line or a JSON list.")
    target = Target(args.out, "embeddings") if args.out or not args.query else None
    if dry_run(args, gateway, args.model):
        return
    usage: dict[str, float] = {}
    asked = vectors(args, gateway, [args.query], "query", usage) if args.query else []
    found = vectors(args, gateway, texts, args.input_type, usage)
    result: dict[str, Any] = {"count": len(found), "dimensions": len(found[0]), "model": args.model}
    if args.query:
        scores = sorted(((cosine(asked[0], v), i) for i, v in enumerate(found)), reverse=True)
        result["ranking"] = [
            {"index": i, "score": round(score, 4), "text": texts[i][:160]}
            for score, i in scores[: args.top]
        ]
    if target:
        rows = [{"text": text, "embedding": vector} for text, vector in zip(texts, found)]
        full = {"model": args.model, "data": rows}
        if args.query:
            full.update(query=args.query, query_embedding=asked[0])
        raw = json.dumps(full, ensure_ascii=False).encode("utf-8")
        result["saved_to"] = [target.save(raw, "json")]
    free = {"note": "Same request as before: nothing was billed now."}
    show({**result, **(cost(gateway, args.model, usage=usage) if usage else free)})


def vectors(
    args: argparse.Namespace, gateway: Gateway, texts: list[str], kind: str, usage: dict[str, float]
) -> list[list[float]]:
    """Embed in batches. Each batch is remembered, so a later failure never bills it again."""
    found: list[list[float]] = []
    for start in range(0, len(texts), EMBED_BATCH):
        batch = texts[start : start + EMBED_BATCH]
        body: dict[str, Any] = {"model": args.model, "input": batch, "extra": {"input_type": kind}}
        if args.dimensions:
            body["dimensions"] = args.dimensions

        def work() -> dict[str, Any]:
            payload = gateway.post_json("/embeddings", body)
            try:
                items = sorted(payload["data"], key=lambda item: int(item.get("index", 0)))
                rows = [[float(x) for x in item["embedding"]] for item in items]
            except (KeyError, TypeError, ValueError, AttributeError):
                raise Unanswered("the vectors had an unexpected form") from None
            if len(rows) != len(batch):
                raise Unanswered(f"{len(rows)} vectors came for {len(batch)} texts")
            return {"vectors": rows, "usage": payload.get("usage") or {"input_tokens": 0}}

        result, new = once("embed", [body], work, again=args.again, fixed=True)
        found += result["vectors"]
        for name, value in result["usage"].items() if new else ():
            usage[name] = usage.get(name, 0) + number(value)
    return found


def cosine(a: list[float], b: list[float]) -> float:
    length = math.sqrt(sum(x * x for x in a)) * math.sqrt(sum(x * x for x in b))
    return sum(x * y for x, y in zip(a, b)) / length if length else 0.0


# --- free look-ups -----------------------------------------------------------------------


def balance(args: argparse.Namespace, gateway: Gateway) -> None:
    show(gateway.look_up("/credits"))


def models(args: argparse.Namespace, gateway: Gateway) -> None:
    wanted, lines = JOBS.get(args.job or "", set()), []
    for model in catalog(Gateway() if args.all else gateway):
        endpoints = set(model.get("endpoints") or [])
        if str(model.get("status")).lower() != "active" or (wanted and not wanted & endpoints):
            continue
        if (args.search or "").lower() not in model["id"].lower():
            continue
        jobs = [job for job, names in JOBS.items() if names & endpoints]
        reads = (model.get("modalities") or {}).get("input") or []
        facts = [model["id"], price_text(model), ", ".join(jobs)]
        facts += [f"reads {', '.join(reads)}"] if reads else []
        facts += [f"context {model['context_window']}"] if model.get("context_window") else []
        lines.append(" | ".join(facts))
    print("\n".join(sorted(lines)) or "No model fits.")


def cost_of(args: argparse.Namespace, gateway: Gateway) -> None:
    for attempt in range(4):
        with gateway.get("/generation", {"id": args.id}) as reply:
            if reply.status == 200:
                try:
                    payload = reply.json()
                except NoAnswer as exc:
                    raise Stop(f"OpenGateway's answer could not be read: {exc}.") from None
                show(payload.get("data") or payload)
                return
            code, message = read_error(reply)
            pending = reply.status == 404 and code in ("generation_pending", "generation_not_found")
            if not pending or attempt == 3:
                raise Refused(reply.status, code, message, paid=False)
            wait = retry_after(reply, 2.0)
        time.sleep(wait)


def login(args: argparse.Namespace) -> None:
    if not sys.stdin.isatty():
        raise Stop(
            "The key is typed in without being shown, so the user has to run this in their own "
            f"terminal, never through the agent or the chat:\n  {LOGIN}"
        )
    key = local.check_key(getpass.getpass("OpenGateway API key (it stays hidden): ").strip())
    credits = Gateway(key).look_up("/credits")
    local.save_key(key)
    print(f"Saved. The balance is ${number(credits.get('balance')):.2f}.")


# --- the command line --------------------------------------------------------------------


def at_least_one(text: str) -> int:
    if not re.fullmatch(r"\+?0*[1-9][0-9]*", text.strip()):
        raise argparse.ArgumentTypeError(f"{text!r} is not a whole number of 1 or more")
    return int(text)


def parser() -> argparse.ArgumentParser:
    main_parser = argparse.ArgumentParser(
        prog="opengateway.py",
        description="Use OpenGateway with the user's own key. Results go to the current folder or "
        "--out, never over an existing file.",
        epilog="Exit codes: 0 done; 1 failed, and this command billed nothing; 2 wrong options; "
        "3 it may have been billed, so tell the user before repeating it.",
    )
    commands = main_parser.add_subparsers(dest="command", required=True, metavar="COMMAND")

    again = "send and bill the very same request once more; only when the user wants that"
    again_embed = (
        "send a batch once more, and bill it, if its answer never arrived; only when the user "
        "wants that. Vectors that did arrive within the last hour are still used again for free"
    )

    def add(name: str, run: Any, about: str, model: Optional[str] = None, **more: Any) -> Any:
        command = commands.add_parser(name, help=about, description=about, **more)
        command.set_defaults(run=run, dry_run=False)
        if model is not None:
            shown = model or f"{DECIDE_MODEL}, or {DECIDE_IMAGE_MODEL} with pictures"
            command.add_argument("--model", default=model, help=f"default {shown}")
            command.add_argument(
                "--dry-run", action="store_true", help="show the price, send nothing"
            )
            command.add_argument(
                "--again",
                action="store_true",
                help=again_embed if run is embed else again,
            )
        return command

    out = {"metavar": "PATH", "help": "folder or file for the result"}
    text_file = {"metavar": "PATH", "help": "read the text from a file"}
    several: dict[str, Any] = {"action": "append", "default": [], "metavar": "PATH"}

    c = add("chat", chat, "Ask a model, or several at once. Paid per token.", CHAT_MODEL)
    c.set_defaults(model=None)  # So that a conversation can keep its own.
    c.add_argument("prompt", nargs="?", help='the whole request, or "-" to read it from stdin')
    c.add_argument("--file", **several, help="add a text file; repeatable")
    c.add_argument("--image", **several, help="show a picture; repeatable")
    searches = ", ".join(f"{price} with {model}" for model, price in SEARCH_PRICES.items())
    c.add_argument("--web", action="store_true", help=f"search the web; each costs {searches}")
    c.add_argument(
        "--compare",
        action="append",
        default=[],
        metavar="ID",
        help="ask this model and the other --compare ones at once and show their answers under "
        "each other; two to five, each is billed",
    )
    c.add_argument(
        "--continue",
        dest="conversation",
        metavar="ID",
        help="carry on a chat: the conversation value that the answer came with; kept for "
        f"{local.KEPT_HOURS} hours",
    )
    c.add_argument(
        "--fallback",
        action="append",
        metavar="ID",
        help="a model that answers if the asked one is blocked; repeatable, tried in this order; "
        f'"none" for nobody; default {", then ".join(CHAT_FALLBACKS)}, with --web only the first',
    )
    c.add_argument("--system", help="standing instructions")
    c.add_argument("--effort", help="reasoning effort: none, minimal, low, medium, high, xhigh")
    c.add_argument(
        "--max-tokens", type=at_least_one, metavar="N", help="longest answer, 1 or more"
    )
    c.add_argument("--temperature", type=float)
    c.add_argument("--json", action="store_true", help="ask for a JSON object")
    c.add_argument("--out", metavar="PATH", help="save the answer there instead of printing it")

    c = add("speak", speak, "Text to speech. $10 per 1M characters.", TTS_MODEL)
    c.add_argument("text", nargs="?", help='the words, or "-" to read them from stdin')
    c.add_argument("--file", **text_file)
    c.add_argument(
        "--voice",
        help="sohee, ryan, aiden, serena, vivian, dylan, eric, uncle_fu or ono_anna; the default "
        "fits the text's language",
    )
    c.add_argument("--language", default="Auto", help="such as Korean or English")
    c.add_argument("--speed", type=float, default=1, help="0.25 to 4")
    c.add_argument("--format", choices=["mp3", "wav", "opus", "flac"])
    c.add_argument("--out", **out)

    about = "Speech to text, up to 100 MiB. $0.002 per minute."
    c = add("transcribe", transcribe, about, STT_MODEL)
    c.add_argument("audio", help="an audio or video file")
    c.add_argument("--language", help="code such as ko or en")
    c.add_argument("--prompt", help="names and terms that occur in it")
    c.add_argument("--out", metavar="PATH", help="save the text there instead of printing it")

    c = add("image", image, "Make or edit pictures. Default model $0.010 each.", IMAGE_MODEL)
    c.add_argument("prompt", help="what to show, or what to change")
    c.add_argument(
        "--from", dest="source", **several, help="a picture to edit; repeatable, to combine several"
    )
    c.add_argument("--size", default="landscape", help="landscape, square, portrait, auto or WxH")
    c.add_argument(
        "--n", type=int, choices=range(1, 11), default=1, metavar="1-10", help="how many"
    )
    some = "some models only"
    c.add_argument("--quality", choices=["auto", "low", "medium", "high"], help=some)
    c.add_argument("--background", choices=["auto", "transparent", "opaque"], help=some)
    c.add_argument("--format", choices=["png", "jpeg", "webp"], help=some)
    c.add_argument("--out", **out)

    about = (
        "Order a video; returns a job ID. $0.038, $0.08 or $0.13 per second at 480p, 768p or 2K."
    )
    c = add("video", video, about, VIDEO_MODEL)
    c.add_argument("prompt", help="what happens, with camera and mood")
    c.add_argument("--image", metavar="PATH", help="a picture to start from")
    c.add_argument("--seconds", type=int, default=6, help="4 to 15, default 6")
    c.add_argument("--ratio", choices=list(VIDEO_SIZES), default="16:9")
    c.add_argument("--resolution", choices=["480p", "768p", "2K"], default="768p")

    c = add("video-status", video_status, "Fetch an ordered video, or list the orders. Free.")
    c.add_argument("job_id", nargs="?")
    c.add_argument("--wait", type=int, default=45, metavar="SECONDS", help="default 45")
    c.add_argument("--out", **out)

    about = (
        "Probabilities, choices and scores about a text or pictures. Paid per token, very cheap."
    )
    c = add(
        "decide",
        decide,
        about,
        "",
        epilog='A --questions file holds {"id": {"type": "noul", "instructions": "Is it spam?", '
        '"criteria": {"true": "...", "false": "..."}}}. For "choice", criteria maps options to '
        'descriptions or null; for "score" it lists the levels from low to high.',
    )
    c.add_argument("text", nargs="?", help='what is judged: text or JSON, or "-" for stdin')
    c.add_argument("--file", **text_file)
    c.set_defaults(asked=[])
    for flag, kind, example in (
        ("--ask", "noul", '"yes/no question"'),
        ("--choose", "choice", '"question | option = when it applies | option"'),
        ("--rate", "score", '"question | lowest level | ... | highest level"'),
    ):
        c.add_argument(
            flag,
            dest="asked",
            action="append",
            metavar="Q",
            help=f"{example}; repeatable",
            type=lambda text, kind=kind: (kind, text),
        )
    c.add_argument("--questions", metavar="PATH", help="JSON file, for exact criteria")
    c.add_argument("--image", **several, help=f"up to {MAX_JUDGED}")
    c.add_argument("--frame", **several, help="video frames in order")
    c.add_argument("--fps", type=float, default=1.0, help="of the frames")

    about = "Vectors to a JSON file, or a ranking by --query. Paid per token."
    c = add("embed", embed, about, EMBED_MODEL)
    c.add_argument("text", nargs="*")
    c.add_argument("--file", metavar="PATH", help="one text per line, or a JSON list")
    c.add_argument("--query", help="rank the texts by how well they match this")
    c.add_argument("--top", type=int, default=20, help="how many of the ranking to show")
    c.add_argument("--input-type", choices=["document", "query"], default="document")
    c.add_argument("--dimensions", type=int, help="2048 or 4096")
    c.add_argument("--out", **out)

    add("balance", balance, "Balance and spending limits. Free.")
    c = add("models", models, "Models and prices. Free.")
    c.add_argument("--for", dest="job", choices=list(JOBS))
    c.add_argument("--search", help="part of an ID")
    c.add_argument("--all", action="store_true", help="also models this key may not use")
    c = add("cost", cost_of, "What one chat answer really cost. Free.")
    c.add_argument("id", help="the id that chat printed")
    add("login", login, "Save the API key. Only the user runs this, in their own terminal.")
    return main_parser


def main() -> int:
    for stream in (sys.stdout, sys.stderr):
        stream.reconfigure(encoding="utf-8", errors="replace")
    args = parser().parse_args()
    key = ""
    try:
        if args.run is login:
            login(args)
            return 0
        try:
            key = local.read_key(LOGIN)
        except Stop:
            if args.run is not models and not args.dry_run:
                raise  # Prices are public.
        args.run(args, Gateway(key))
        if not local.unrecorded:
            return 0
        message, code = "", MAYBE_BILLED
    except Stop as stop:
        message, code = str(stop), stop.code
    except BrokenPipeError:  # Somebody read only the start of the output, as "| head" does.
        os.dup2(os.open(os.devnull, os.O_WRONLY), sys.stdout.fileno())
        return 0
    except KeyboardInterrupt:
        message = "Stopped. A paid request that was already sent may still be billed."
        code = MAYBE_BILLED
    except Exception as exc:
        traceback.print_exc()
        message = f"Unexpected {type(exc).__name__}. A paid request may have been billed."
        code = MAYBE_BILLED
    if local.unrecorded:
        message, code = " ".join(filter(None, [message, *local.unrecorded])), MAYBE_BILLED
    print("Error: " + (message.replace(key, "[API key]") if key else message), file=sys.stderr)
    return code


if __name__ == "__main__":
    sys.exit(main())
