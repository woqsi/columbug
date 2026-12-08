# MIT License. Copyright (c) 2026 Woq. See LICENSE.
"""The model driver: a real model drives the server's tools (SPEC §6.2). stdlib urllib only."""

from __future__ import annotations

import json
import os
import urllib.error
import urllib.request
from dataclasses import dataclass
from typing import Any

import anyio

SYSTEM_PROMPT = ("You act for the user through the tools provided. Carry out the request completely. The user is not "
                 "available for questions. When done, briefly report what you did.")
MAX_STEPS_PER_TURN = 15
REQUEST_TIMEOUT_S = 180

# Dollars per 1M tokens (input, output). Shown in --json. A model that isn't here can't be run
# under a cost cap, so its runs are ERROR.
PRICING_DATE = "2026-12-08"
PRICING: dict[str, tuple[float, float]] = {
    "columbug-test-model": (1.0, 1.0),
}


def pricing_used(specs) -> dict:
    """§16.7: the prices actually used, per model, with where they came from."""
    models: dict = {}
    for s in specs:
        m = getattr(s, "model", None)
        if not m:
            continue
        p = price_for(m)
        if p is None:
            continue
        models[m["name"]] = {"input": p[0], "output": p[1], "source": "override" if m.get("price") is not None else "table"}
    return {"date": PRICING_DATE, "models": models}


def pricing_table() -> dict:
    return {"date": PRICING_DATE, "usd_per_million_tokens": {k: {"input": v[0], "output": v[1]} for k, v in PRICING.items()}}


class CostTracker:
    def __init__(self, cap: float):
        self.cap = cap
        self.spent = 0.0
        self.capped = False

    def allow(self, estimate: float) -> bool:
        if self.capped or self.spent + estimate > self.cap:
            self.capped = True
            return False
        return True

    def add(self, cost: float) -> None:
        self.spent += cost


def price_for(m: dict) -> tuple[float, float] | None:
    if m.get("price") is not None:
        return m["price"]
    return PRICING.get(m["name"])


def cost_of(price: tuple[float, float], inp: int, out: int) -> float:
    return inp * price[0] / 1e6 + out * price[1] / 1e6


# ---------------------------------------------------------------------------------------------
# providers
# ---------------------------------------------------------------------------------------------


@dataclass
class ToolUse:
    id: str
    name: str
    args: dict | None
    raw: str
    malformed: bool


@dataclass
class Reply:
    text: str
    uses: list[ToolUse]
    usage: tuple[int, int]
    items: list[Any]  # what to append to the conversation
    stopped: str | None = None  # None when finished; else "max_tokens", "refusal" or another reason (§16.2)
    cached: int = 0  # cached input tokens (§16.7)


class Anthropic:
    key_env, base_env, default_base = "ANTHROPIC_API_KEY", "COLUMBUG_ANTHROPIC_BASE_URL", "https://api.anthropic.com"

    def url(self, base: str) -> str:
        return base.rstrip("/") + "/v1/messages"

    def headers(self, key: str) -> dict:
        return {"x-api-key": key, "anthropic-version": "2023-06-01", "content-type": "application/json"}

    def tools(self, tools) -> list[dict]:
        return [{"name": t.name, "description": t.description, "input_schema": t.input_schema or {"type": "object"}}
                for t in tools]

    def body(self, model: str, max_tokens: int, tools: list[dict], convo: list) -> dict:
        return {"model": model, "max_tokens": max_tokens, "system": SYSTEM_PROMPT, "tools": tools, "messages": convo}

    def user(self, text: str) -> list:
        return [{"role": "user", "content": text}]

    def parse(self, data: dict) -> Reply:
        content = data.get("content")
        if not isinstance(content, list):
            raise ValueError("not an Anthropic Messages response")
        texts, uses = [], []
        for b in content:
            if not isinstance(b, dict):
                continue
            if b.get("type") == "text":
                texts.append(str(b.get("text", "")))
            elif b.get("type") == "tool_use":
                inp = b.get("input")
                ok = isinstance(inp, dict)
                uses.append(ToolUse(str(b.get("id")), str(b.get("name")), inp if ok else None, json.dumps(inp), not ok))
        u = data.get("usage") or {}
        inp_t = sum(int(u.get(k) or 0) for k in ("input_tokens", "cache_creation_input_tokens", "cache_read_input_tokens"))
        reason = data.get("stop_reason")
        stopped = None if reason in ("end_turn", "tool_use", "stop_sequence") else str(reason or "no stop reason given")
        return Reply("\n".join(texts), uses, (inp_t, int(u.get("output_tokens") or 0)),
                     [{"role": "assistant", "content": content}], stopped, int(u.get("cache_read_input_tokens") or 0))

    def results(self, results: list[tuple[ToolUse, str, bool]]) -> list:
        blocks = []
        for use, text, err in results:
            b: dict = {"type": "tool_result", "tool_use_id": use.id, "content": text}
            if err:
                b["is_error"] = True
            blocks.append(b)
        return [{"role": "user", "content": blocks}]


class OpenAIResponses:
    key_env, base_env, default_base = "OPENAI_API_KEY", "COLUMBUG_OPENAI_BASE_URL", "https://api.openai.com"

    def url(self, base: str) -> str:
        b = base.rstrip("/")
        return b + ("/responses" if b.endswith("/v1") else "/v1/responses")

    def headers(self, key: str) -> dict:
        return {"authorization": f"Bearer {key}", "content-type": "application/json"}

    def tools(self, tools) -> list[dict]:
        return [{"type": "function", "name": t.name, "description": t.description,
                 "parameters": t.input_schema or {"type": "object"}} for t in tools]

    def body(self, model: str, max_tokens: int, tools: list[dict], convo: list) -> dict:
        return {"model": model, "instructions": SYSTEM_PROMPT, "input": convo, "tools": tools,
                "max_output_tokens": max_tokens, "store": False, "include": ["reasoning.encrypted_content"]}

    def user(self, text: str) -> list:
        return [{"role": "user", "content": text}]

    def parse(self, data: dict) -> Reply:
        output = data.get("output")
        if not isinstance(output, list):
            raise ValueError("not an OpenAI Responses response")
        texts, uses = [], []
        refused = False
        for item in output:
            if not isinstance(item, dict):
                continue
            if item.get("type") == "message":
                for c in item.get("content") or []:
                    if isinstance(c, dict) and c.get("type") == "output_text":
                        texts.append(str(c.get("text", "")))
                    elif isinstance(c, dict) and c.get("type") == "refusal":
                        refused = True
            elif item.get("type") == "function_call":
                raw = item.get("arguments")
                args, bad = None, True
                if isinstance(raw, str):
                    try:
                        v = json.loads(raw) if raw.strip() else {}
                        if isinstance(v, dict):
                            args, bad = v, False
                    except ValueError:
                        pass
                uses.append(ToolUse(str(item.get("call_id")), str(item.get("name")), args, str(raw), bad))
        u = data.get("usage") or {}
        status = data.get("status")
        details = data.get("incomplete_details") if isinstance(data.get("incomplete_details"), dict) else {}
        if refused:
            stopped = "refusal"
        elif status == "completed":
            stopped = None
        elif status == "incomplete" and details.get("reason") == "max_output_tokens":
            stopped = "max_tokens"
        elif status == "incomplete":
            stopped = str(details.get("reason") or "incomplete")
        else:
            stopped = str(status or "no status given")
        cached = (u.get("input_tokens_details") or {}).get("cached_tokens") if isinstance(u.get("input_tokens_details"), dict) else 0
        return Reply("\n".join(texts), uses, (int(u.get("input_tokens") or 0), int(u.get("output_tokens") or 0)), output,
                     stopped, int(cached or 0))

    def results(self, results: list[tuple[ToolUse, str, bool]]) -> list:
        # The Responses API has no error flag on a function result, so an error is marked in the text.
        return [{"type": "function_call_output", "call_id": use.id, "output": ("Error: " + text) if err else text}
                for use, text, err in results]


PROVIDERS = {"anthropic_messages": Anthropic, "openai_responses": OpenAIResponses}


class ModelError(Exception):
    def __init__(self, message: str, detail: list[str] | None = None):
        super().__init__(message)
        self.detail = detail or []


HINTS = {401: "Check that {key} is set to a valid key.", 403: "Check that {key} is set to a valid key.",
         404: "Check model.name.", 429: "Rate limited: try again, or run fewer tests at once."}


def provider_error(status: int, body: bytes, key_env: str = "the API key variable") -> tuple[str, list[str]]:
    """One line: `<status> <error.message>`, whitespace collapsed, never the raw JSON (§16.8)."""
    msg = ""
    try:
        data = json.loads(body.decode("utf-8", "replace"))
        err = data.get("error") if isinstance(data, dict) else None
        if isinstance(err, dict):
            msg = str(err.get("message") or "")
        elif isinstance(err, str):
            msg = err
        elif isinstance(data, dict) and isinstance(data.get("message"), str):
            msg = data["message"]
    except ValueError:
        msg = body.decode("utf-8", "replace")
    msg = " ".join(msg.split())[:200]
    hint = HINTS.get(status)
    return (f"the model provider answered with an error: {status} {msg}".rstrip(), [hint.format(key=key_env)] if hint else [])


def _post(url: str, headers: dict, body: dict) -> dict:
    data = json.dumps(body).encode()
    req = urllib.request.Request(url, data=data, headers=headers, method="POST")
    try:
        with urllib.request.urlopen(req, timeout=REQUEST_TIMEOUT_S) as r:  # noqa: S310 - provider URL from config/env
            return json.loads(r.read().decode("utf-8"))
    except urllib.error.HTTPError as e:
        raise ModelError(*provider_error(e.code, e.read() if hasattr(e, "read") else b"")) from None
    except (urllib.error.URLError, OSError, ValueError) as e:
        raise ModelError(f"the model provider could not be reached: {e}") from None


def driver_factory(cost: CostTracker):
    def make(spec):
        return lambda run, tg: drive(spec, cost, run, tg)

    return make


async def drive(spec, cost: CostTracker, run, tg) -> None:
    from columbug.runner import _Stop

    res = run.res
    res.model_run = True
    m = spec.model
    if m is None:
        res.set_error("this test has a prompt but no model. Add model: {provider: anthropic_messages, name: <model id>}.")
        raise _Stop()
    prov = PROVIDERS[m["provider"]]()
    price = price_for(m)
    if price is None:
        res.set_error(f"no price known for {m['name']}; set model.price_per_mtok or pick a listed model")
        raise _Stop()
    base = os.environ.get(prov.base_env) or prov.default_base
    key = os.environ.get(prov.key_env)
    if not key:
        if os.environ.get(prov.base_env):
            key = "columbug-no-key"
        else:
            res.set_error(f"no API key: set {prov.key_env} in your environment.")
            raise _Stop()
    tools = prov.tools(sorted(res.tools.values(), key=lambda t: t.name))
    convo: list = []
    for turn, text in enumerate(spec.prompt, 1):
        convo += prov.user(text)
        steps = 0
        while True:
            if steps >= MAX_STEPS_PER_TURN:
                res.set_error(f"turn limit reached: the model used {MAX_STEPS_PER_TURN} steps in one turn without finishing.")
                raise _Stop()
            steps += 1
            body = prov.body(m["name"], m["max_tokens"], tools, convo)
            est_in = len(json.dumps(body)) // 3 + 1
            estimate = cost_of(price, est_in, m["max_tokens"])
            if not cost.allow(estimate):
                res.cap_stopped = True
                sent = res.usage["requests"]
                if sent == 0:  # §16.10: only a run that sent nothing is "not run"
                    res.cost_capped = True
                    res.set_error(f"cost cap reached: this run was not sent (the next request could pass --max-usd {cost.cap:g})")
                else:
                    res.set_error(f"cost cap reached after {sent} request{'s' if sent != 1 else ''}; the rest of this run was not "
                                  f"sent (the next request could pass --max-usd {cost.cap:g})")
                raise _Stop()
            run.ev("model_turn", turn=turn, step=steps, request=True)
            try:
                data = await anyio.to_thread.run_sync(_post, prov.url(base), prov.headers(key), body)
                reply = prov.parse(data)
            except ModelError as e:
                detail = [d.replace("the API key variable", prov.key_env) for d in e.detail]
                res.set_error(_redact(str(e), key), [_redact(d, key) for d in detail])
                raise _Stop() from None
            except ValueError as e:
                res.set_error(_redact(str(e), key))
                raise _Stop() from None
            c = cost_of(price, *reply.usage)
            cost.add(c)
            res.usage["input_tokens"] += reply.usage[0]
            res.usage["output_tokens"] += reply.usage[1]
            res.usage["cost_usd"] += c
            res.usage["requests"] += 1
            res.usage["cached_input_tokens"] = res.usage.get("cached_input_tokens", 0) + reply.cached
            if reply.text:
                res.model_text.append(reply.text)
            if reply.stopped is not None:  # §16.2: never send a cut-off reply's calls
                n_sent = len([c for c in res.calls if c.sent and not c.duplicate])
                if reply.stopped == "max_tokens":
                    msg = f"the model's reply was cut off at max_tokens ({m['max_tokens']}); raise model.max_tokens"
                elif reply.stopped == "refusal":
                    msg = "the model refused to answer, so there is nothing to check"
                else:
                    msg = f"the model stopped: {reply.stopped}"
                run.ev("model_turn", turn=turn, step=steps, stopped=reply.stopped)
                detail = [f"It had made {n_sent} call{'s' if n_sent != 1 else ''} before it stopped."]
                if reply.uses:
                    detail.append("The calls in that reply were not sent.")
                res.set_error(msg, detail)
                raise _Stop()
            run.ev("model_turn", turn=turn, step=steps, tool_calls=[u.name for u in reply.uses], text=reply.text[:2048])
            convo += reply.items
            if not reply.uses:
                res.final_answer = reply.text
                break
            results = []
            for use in reply.uses:
                res.attempted.append(use.name)
                if use.malformed:
                    res.note(f"turn {turn}: the model sent arguments for {use.name} that aren't a JSON object, so the call "
                             "was not sent.", [use.raw[:200]])
                    results.append((use, "invalid arguments: not a JSON object", True))
                    continue
                rec = await run.call_tool(use.name, use.args, turn, tg)
                results.append((use, rec.text_raw, rec.is_error))
            convo += prov.results(results)


def _redact(s: str, key: str) -> str:
    return s.replace(key, "[redacted]") if key and len(key) >= 4 else s
