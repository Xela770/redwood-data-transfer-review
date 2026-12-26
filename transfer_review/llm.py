"""One model layer: chat() works with any provider, chosen by settings, never by code.

Model names are "<endpoint>:<model>", for example "anthropic:claude-sonnet-5-5",
"bedrock:<model id>", "together:deepseek-ai/DeepSeek-V4.1-Flash" or "local:<model>".
DeepSeek models: US-based zero-data-retention (ZDR) hosts only, such as Amazon Bedrock,
Together AI, Fireworks AI. Never DeepSeek's own API (api.deepseek.com).

Built-in endpoints: anthropic, bedrock, openrouter, openai. Any other endpoint N is set with
RTR_ENDPOINT_N_BASE_URL, RTR_ENDPOINT_N_API_KEY and RTR_ENDPOINT_N_FORMAT (openai | anthropic).
A model with no price in models.csv is refused before any call. Every reply carries its cost."""
from __future__ import annotations

import csv
import fnmatch
import hashlib
import json
import os
import threading
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable

_HERE = Path(__file__).resolve().parent
_DEFAULT_ENV = _HERE.parent / "settings.env"


class LLMError(Exception):
    """Base error. .code is a short UPPER_SNAKE reason agents can log."""
    code = "LLM_ERROR"


class ConfigError(LLMError):
    code = "CONFIG"


class NoCredentials(LLMError):
    code = "NO_CREDENTIALS"


class UnpricedModel(LLMError):
    code = "UNPRICED_MODEL"


class CapabilityError(LLMError):
    code = "CAPABILITY"


class ProviderError(LLMError):
    code = "PROVIDER_ERROR"


# ---------------------------------------------------------------- config ---

def load_env(path: str | os.PathLike | None = None) -> bool:
    """Load KEY=VALUE lines from settings.env into os.environ (never overwrites,
    never prints values). Returns False if the file is absent."""
    p = Path(path) if path else _DEFAULT_ENV
    if p is None or not p.is_file():
        return False
    for line in p.read_text(encoding="utf-8-sig").splitlines():
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        k, v = line.split("=", 1)
        k, v = k.strip(), v.strip().strip('"').strip("'")
        if k and v and k not in os.environ:
            os.environ[k] = v
    return True


_ROLES = {"default": "RTR_MODEL_DEFAULT", "fast": "RTR_MODEL_FAST", "judge": "RTR_MODEL_JUDGE"}
_ROLE_FALLBACK = {"default": "claude-sonnet-5-5", "fast": "claude-haiku-5-5", "judge": "claude-opus-5-5"}


def resolve(ref: str) -> str:
    """Turn a role or bare model into a full "endpoint:model" ref."""
    ref = (ref or "default").strip()
    if ref in _ROLES:
        ref = os.environ.get(_ROLES[ref]) or _ROLE_FALLBACK[ref]
    if ":" not in ref:
        ref = f"{os.environ.get('RTR_PROVIDER', 'anthropic')}:{ref}"
    return ref


def split_ref(ref: str) -> tuple[str, str]:
    ep, model = resolve(ref).split(":", 1)
    return ep.lower(), model


@dataclass
class Endpoint:
    name: str
    format: str            # "anthropic" | "bedrock" | "openai"
    base_url: str | None
    api_key: str | None


def endpoint(name: str) -> Endpoint:
    e = os.environ.get
    if name == "anthropic":
        return Endpoint(name, "anthropic", e("ANTHROPIC_BASE_URL"), e("ANTHROPIC_API_KEY"))
    if name == "bedrock":
        return Endpoint(name, "bedrock", None, e("AWS_BEARER_TOKEN_BEDROCK"))
    if name == "openrouter":
        return Endpoint(name, "openai", "https://openrouter.ai/api/v1", e("OPENROUTER_API_KEY"))
    if name == "openai":
        return Endpoint(name, "openai", e("OPENAI_BASE_URL"), e("OPENAI_API_KEY"))
    up = name.upper().replace("-", "_")
    base = e(f"RTR_ENDPOINT_{up}_BASE_URL")
    if not base:
        raise ConfigError(f"unknown endpoint '{name}': set RTR_ENDPOINT_{up}_BASE_URL in settings.env")
    fmt = (e(f"RTR_ENDPOINT_{up}_FORMAT") or "openai").lower()
    if fmt not in ("openai", "anthropic"):
        raise ConfigError(f"RTR_ENDPOINT_{up}_FORMAT must be openai or anthropic")
    return Endpoint(name, fmt, base, e(f"RTR_ENDPOINT_{up}_API_KEY") or "none")


def has_credentials(ref: str = "default") -> bool:
    """True if a live call to this model could be attempted. Use it to decide
    whether to shelve API steps (exit 2 / BLOCKED note) instead of crashing."""
    try:
        ep = endpoint(split_ref(ref)[0])
    except ConfigError:
        return False
    if ep.format == "bedrock":
        return bool(ep.api_key or os.environ.get("AWS_ACCESS_KEY_ID") or os.environ.get("AWS_PROFILE"))
    return bool(ep.api_key)


# ----------------------------------------------------------- price/catalog --

@dataclass
class ModelInfo:
    pattern: str
    input_per_mtok: float | None    # None = use the provider's reported cost
    output_per_mtok: float | None
    cache_read_per_mtok: float | None
    vision: bool
    tools: bool


def _catalog_path() -> Path:
    for p in (os.environ.get("RTR_MODELS_CSV"), str(_HERE / "models.csv")):
        if p and Path(p).is_file():
            return Path(p)
    raise ConfigError("models.csv not found (set RTR_MODELS_CSV)")


def _num(s: str) -> float | None:
    s = (s or "").strip()
    return None if s in ("", "reported") else float(s)


def model_info(ref: str) -> ModelInfo:
    full = resolve(ref)
    with open(_catalog_path(), newline="", encoding="utf-8-sig") as f:
        rows = [r for r in csv.DictReader(f) if r.get("ref") and not r["ref"].startswith("#")]
    for r in rows:                                    # first match wins: put exact rows above wildcards
        if fnmatch.fnmatchcase(full, r["ref"].strip()):
            inp = (r.get("input_usd_per_mtok") or "").strip()
            if inp == "":
                break                                  # listed but unpriced
            return ModelInfo(r["ref"], _num(inp), _num(r.get("output_usd_per_mtok", "")),
                             _num(r.get("cache_read_usd_per_mtok", "")),
                             (r.get("vision") or "").strip().lower() == "yes",
                             (r.get("tools") or "").strip().lower() == "yes")
    raise UnpricedModel(f"no price for '{full}' in models.csv: add a row before calling it")


# ----------------------------------------------------------------- reply ---

@dataclass
class Usage:
    model: str
    input_tokens: int = 0
    output_tokens: int = 0
    cache_read_tokens: int = 0
    cache_write_tokens: int = 0          # all cache writes (5m + 1h)
    cache_write_1h_tokens: int = 0       # the part written with the 1-hour lifetime
    cost_usd: float = 0.0

    def as_dict(self) -> dict:          
        return {"model": self.model, "input_tokens": self.input_tokens,
                "output_tokens": self.output_tokens, "cost_usd": round(self.cost_usd, 6),
                "cache_read_tokens": self.cache_read_tokens, "cache_write_tokens": self.cache_write_tokens,
                "cache_write_1h_tokens": self.cache_write_1h_tokens}


@dataclass
class Reply:
    content: list[dict]          # Anthropic-shape blocks: {"type":"text","text"} / {"type":"tool_use","id","name","input"}
    stop_reason: str             # "end_turn" | "tool_use" | "max_tokens" | "other"
    usage: Usage
    latency_ms: int = 0
    effort_applied: bool = False
    thinking_applied: bool = False
    first_text_ms: int | None = None      # streaming only: time to the first text piece
    raw: Any = field(default=None, repr=False)

    @property
    def text(self) -> str:
        return "".join(b.get("text", "") for b in self.content if b.get("type") == "text")

    @property
    def tool_calls(self) -> list[dict]:
        return [b for b in self.content if b.get("type") == "tool_use"]


def _cost(info: ModelInfo, u: Usage, reported: float | None) -> float:
    if info.input_per_mtok is None:
        if reported is None:
            raise UnpricedModel(f"'{u.model}' is priced as 'reported' but the provider returned no cost")
        return float(reported)
    cr = info.cache_read_per_mtok if info.cache_read_per_mtok is not None else info.input_per_mtok
    w1h = min(u.cache_write_1h_tokens, u.cache_write_tokens)
    w5m = u.cache_write_tokens - w1h
    # cache writes: 1.25x input for the 5-minute lifetime, 2x for 1 hour (Anthropic rule; 0 elsewhere)
    return (u.input_tokens * info.input_per_mtok + u.output_tokens * (info.output_per_mtok or 0)
            + u.cache_read_tokens * cr + w5m * info.input_per_mtok * 1.25 + w1h * info.input_per_mtok * 2.0) / 1e6


# ------------------------------------------------------------------ call ---

def chat(model: str = "default", *, messages: list[dict], system: str | None = None,
         tools: list[dict] | None = None, max_tokens: int = 1024, temperature: float | None = None,
         cache_system: bool = False, timeout: float = 120.0, retries: int = 2,
         effort: str | None = None, cache: str | None = "5m", thinking: str | None = None,
         on_text: Callable[[str], None] | None = None) -> Reply:
    """One model call. `tools` use the Anthropic shape: {"name","description","input_schema"}.
    `cache`: prompt caching, on by default: "5m" | "1h" | None (off). Keep stable text (system prompt,
    tools, fixed context) first and identical between calls; put what changes last. Prompts under the
    provider's minimum (512 tokens on Claude 5.5) are simply not cached. `cache_system` is the v1.0 name,
    kept so old calls still work. `effort` is a hint: low | medium | high | xhigh | max; None = default.
    `thinking`: None = the model's default, "off" = answer without thinking first where the model allows it.
    `on_text`: called with each piece of reply text as it arrives (streaming); the full Reply is still returned."""
    if effort is not None and effort not in _EFFORTS:
        raise ConfigError(f"effort must be one of {_EFFORTS}")
    if cache not in (None, "5m", "1h"):
        raise ConfigError('cache must be "5m", "1h" or None')
    if thinking not in (None, "off"):
        raise ConfigError('thinking must be None or "off"')
    full = resolve(model)
    ep_name, model_id = split_ref(full)
    info = model_info(full)                         # refuses unpriced models before spending
    if tools and not info.tools:
        raise CapabilityError(f"{full} is not marked tools=yes in models.csv")
    if _has_images(messages) and not info.vision:
        raise CapabilityError(f"{full} is not marked vision=yes in models.csv")
    if not has_credentials(full):
        raise NoCredentials(f"no credentials for endpoint '{ep_name}' in settings.env")
    ep = endpoint(ep_name)
    fn = _call_anthropic if ep.format in ("anthropic", "bedrock") else _call_openai
    opts = {"messages": messages, "system": system, "tools": tools, "max_tokens": max_tokens,
            "temperature": temperature, "cache": cache, "timeout": timeout, "effort": effort,
            "thinking": thinking}
    if thinking == "off" and ep.format in ("anthropic", "bedrock"):
        _thinking_param(model_id, effort)            # refuse a combination the API would reject, before any call
    last: Exception | None = None
    for attempt in range(retries + 1):
        t0 = time.monotonic()
        state = {"t0": t0, "first": None, "sent": False}

        def emit(piece: str) -> None:
            if not piece:
                return
            if state["first"] is None:
                state["first"] = int((time.monotonic() - t0) * 1000)
            state["sent"] = True
            on_text(piece)

        try:
            reply, reported = fn(ep, model_id, opts, emit if on_text else None)
            reply.first_text_ms = state["first"]
            reply.usage.model = full
            reply.usage.cost_usd = _cost(info, reply.usage, reported)
            reply.latency_ms = int((time.monotonic() - t0) * 1000)
            return reply
        except LLMError:
            raise
        except Exception as e:                       # network / rate limit / 5xx
            last = e
            if state["sent"]:
                break                                # text already went out; a retry would repeat it
            status = getattr(e, "status_code", None)
            if status is not None and 400 <= status < 500 and status not in (408, 409, 429):
                break
            time.sleep(2 ** attempt)
    raise ProviderError(f"{full}: {type(last).__name__}: {last}")


_EFFORTS = ("low", "medium", "high", "xhigh", "max")
_MAX_BREAKPOINTS = 4


def _count_markers(messages: list[dict]) -> int:
    n = 0
    for m in messages:
        c = m.get("content")
        if isinstance(c, list):
            n += sum(1 for b in c if isinstance(b, dict) and "cache_control" in b)
    return n


def apply_cache(messages: list[dict], system: str | None, tools: list[dict] | None, ttl: str | None):
    """Anthropic-format request parts with cache breakpoints added; the caller's lists are not changed.
    Order of priority within the 4-breakpoint limit: tools, system, end of conversation."""
    sys_out: Any = system
    tools_out = tools
    msgs_out = messages
    if not ttl:
        return msgs_out, sys_out, tools_out
    cc = {"type": "ephemeral"} if ttl == "5m" else {"type": "ephemeral", "ttl": "1h"}
    budget = _MAX_BREAKPOINTS - _count_markers(messages)
    if tools and budget > 0:
        tools_out = [dict(t) for t in tools]
        tools_out[-1]["cache_control"] = dict(cc)
        budget -= 1
    if system and budget > 0:
        sys_out = [{"type": "text", "text": system, "cache_control": dict(cc)}]
        budget -= 1
    if messages and budget > 0:
        last = dict(messages[-1])
        c = last.get("content")
        blocks = [{"type": "text", "text": c}] if isinstance(c, str) else [dict(b) for b in (c or [])]
        if blocks and not any("cache_control" in b for b in blocks):
            blocks[-1]["cache_control"] = {"type": "ephemeral"}   # the moving tail always uses 5m
            last["content"] = blocks
            msgs_out = list(messages[:-1]) + [last]
    return msgs_out, sys_out, tools_out


def _has_images(messages: list[dict]) -> bool:
    for m in messages:
        c = m.get("content")
        if isinstance(c, list) and any(b.get("type") == "image" for b in c):
            return True
    return False


# --- Anthropic Messages format (direct, Bedrock, any Anthropic-compatible URL)

_CLIENTS: dict[tuple, Any] = {}
_CLIENTS_LOCK = threading.Lock()


def _client(ep: Endpoint):
    """One SDK client per endpoint, reused for every call (keeps the connection warm)."""
    region = os.environ.get("AWS_REGION", "us-east-1") if ep.format == "bedrock" else ""
    key_tag = hashlib.sha256((ep.api_key or "").encode()).hexdigest()[:12]   # never keep the key itself as a dict key
    k = (ep.format, ep.name, ep.base_url or "", region, key_tag)
    with _CLIENTS_LOCK:
        c = _CLIENTS.get(k)
        if c is None:
            if ep.format == "bedrock":
                import anthropic
                kw = {"aws_region": region}
                if ep.api_key:
                    kw["api_key"] = ep.api_key
                c = anthropic.AnthropicBedrock(max_retries=0, **kw)
            elif ep.format == "anthropic":
                import anthropic
                kw = {"api_key": ep.api_key}
                if ep.base_url:
                    kw["base_url"] = ep.base_url
                c = anthropic.Anthropic(max_retries=0, **kw)
            else:
                import openai
                kw = {"api_key": ep.api_key}
                if ep.base_url:
                    kw["base_url"] = ep.base_url
                c = openai.OpenAI(max_retries=0, **kw)
            _CLIENTS[k] = c
        return c


def _thinking_param(model_id: str, effort: str | None) -> dict | None:
    """What thinking="off" means for this Claude model, or None if it can't be turned off."""
    if "haiku-5-5" in model_id:
        mode = {"type": "disabled"}
    elif "sonnet-5-5" in model_id:
        mode = {"type": "between_tools"}          # answers without thinking first; may still think between tools
    else:
        return None                               # e.g. Opus 5.5: thinking can't be turned off
    if effort in ("xhigh", "max"):
        raise ConfigError(f'thinking="off" needs effort high or lower on {model_id}')
    return mode


def _call_anthropic(ep, model_id, o, emit):
    client = _client(ep).with_options(timeout=o["timeout"])
    messages, system, tools = apply_cache(o["messages"], o["system"], o["tools"], o["cache"])
    req: dict[str, Any] = {"model": model_id, "max_tokens": o["max_tokens"], "messages": messages}
    if system:
        req["system"] = system
    if tools:
        req["tools"] = tools
    if o["temperature"] is not None:
        req["temperature"] = o["temperature"]
    if o["effort"]:
        req["output_config"] = {"effort": o["effort"]}
    think = _thinking_param(model_id, o["effort"]) if o["thinking"] == "off" else None
    if think:
        req["thinking"] = think
    if emit:
        with client.messages.stream(**req) as s:
            for piece in s.text_stream:
                emit(piece)
            r = s.get_final_message()
    else:
        r = client.messages.create(**req)
    blocks = []
    for b in r.content:
        if b.type == "text":
            blocks.append({"type": "text", "text": b.text})
        elif b.type == "tool_use":
            blocks.append({"type": "tool_use", "id": b.id, "name": b.name, "input": b.input})
    u = r.usage
    usage = Usage(model="", input_tokens=u.input_tokens or 0, output_tokens=u.output_tokens or 0,
                  cache_read_tokens=getattr(u, "cache_read_input_tokens", 0) or 0,
                  cache_write_tokens=getattr(u, "cache_creation_input_tokens", 0) or 0,
                  cache_write_1h_tokens=getattr(getattr(u, "cache_creation", None), "ephemeral_1h_input_tokens", 0) or 0)
    stop = r.stop_reason if r.stop_reason in ("end_turn", "tool_use", "max_tokens") else "other"
    return Reply(blocks, stop, usage, effort_applied=bool(o["effort"]), thinking_applied=bool(think), raw=r), None


# --- OpenAI Chat Completions format (OpenAI, Together AI, Fireworks AI, local servers ...)
#     DeepSeek models: US-based ZDR hosts only (Amazon Bedrock, Together AI, Fireworks AI); never api.deepseek.com.

def to_openai_messages(messages: list[dict], system: str | None) -> list[dict]:
    out: list[dict] = [{"role": "system", "content": system}] if system else []
    for m in messages:
        c = m["content"]
        if isinstance(c, str):
            out.append({"role": m["role"], "content": c})
            continue
        if m["role"] == "assistant":
            text = "".join(b.get("text", "") for b in c if b["type"] == "text")
            calls = [{"id": b["id"], "type": "function",
                      "function": {"name": b["name"], "arguments": json.dumps(b["input"])}}
                     for b in c if b["type"] == "tool_use"]
            msg: dict[str, Any] = {"role": "assistant", "content": text or None}
            if calls:
                msg["tool_calls"] = calls
            out.append(msg)
            continue
        parts: list[dict] = []
        for b in c:                                   # user turn: tool results become their own messages
            if b["type"] == "tool_result":
                rc = b.get("content", "")
                if isinstance(rc, list):
                    rc = "".join(x.get("text", "") for x in rc if x.get("type") == "text")
                if b.get("is_error"):
                    rc = f"ERROR: {rc}"
                out.append({"role": "tool", "tool_call_id": b["tool_use_id"], "content": rc})
            elif b["type"] == "text":
                parts.append({"type": "text", "text": b["text"]})
            elif b["type"] == "image":
                s = b["source"]
                parts.append({"type": "image_url",
                              "image_url": {"url": f"data:{s['media_type']};base64,{s['data']}"}})
        if parts:
            out.append({"role": "user", "content": parts})
    return out


def to_openai_tools(tools: list[dict]) -> list[dict]:
    return [{"type": "function", "function": {"name": t["name"], "description": t.get("description", ""),
                                              "parameters": t["input_schema"]}} for t in tools]


def from_openai_choice(choice) -> tuple[list[dict], str]:
    msg = choice.message
    blocks: list[dict] = []
    if msg.content:
        blocks.append({"type": "text", "text": msg.content})
    for tc in (msg.tool_calls or []):
        try:
            args = json.loads(tc.function.arguments or "{}")
        except json.JSONDecodeError:
            args = {"_unparsed": tc.function.arguments}
        blocks.append({"type": "tool_use", "id": tc.id, "name": tc.function.name, "input": args})
    fr = choice.finish_reason
    stop = {"stop": "end_turn", "tool_calls": "tool_use", "length": "max_tokens"}.get(fr, "other")
    if any(b["type"] == "tool_use" for b in blocks):
        stop = "tool_use"
    return blocks, stop


def _call_openai(ep, model_id, o, emit):
    client = _client(ep).with_options(timeout=o["timeout"])
    req: dict[str, Any] = {"model": model_id, "max_tokens": o["max_tokens"],
                           "messages": to_openai_messages(o["messages"], o["system"])}
    if o["tools"]:
        req["tools"] = to_openai_tools(o["tools"])
    if o["temperature"] is not None:
        req["temperature"] = o["temperature"]
    applied = False
    if ep.name == "openrouter":
        extra: dict[str, Any] = {"usage": {"include": True}}
        if o["effort"]:
            extra["reasoning"] = {"effort": "high" if o["effort"] in ("xhigh", "max") else o["effort"]}
            applied = True
        req["extra_body"] = extra
    if emit:
        req["stream"] = True
        req["stream_options"] = {"include_usage": True}
        text, calls, finish, u = [], {}, None, None
        for ch in client.chat.completions.create(**req):
            if getattr(ch, "usage", None) is not None:
                u = ch.usage
            for c in (ch.choices or []):
                d = c.delta
                if getattr(d, "content", None):
                    text.append(d.content)
                    emit(d.content)
                for tc in (getattr(d, "tool_calls", None) or []):
                    slot = calls.setdefault(tc.index, {"id": None, "name": "", "args": ""})
                    if tc.id:
                        slot["id"] = tc.id
                    if tc.function and tc.function.name:
                        slot["name"] += tc.function.name
                    if tc.function and tc.function.arguments:
                        slot["args"] += tc.function.arguments
                if c.finish_reason:
                    finish = c.finish_reason
        blocks: list[dict] = [{"type": "text", "text": "".join(text)}] if text else []
        for i in sorted(calls):
            sl = calls[i]
            try:
                args = json.loads(sl["args"] or "{}")
            except json.JSONDecodeError:
                args = {"_unparsed": sl["args"]}
            blocks.append({"type": "tool_use", "id": sl["id"] or f"call_{i}", "name": sl["name"], "input": args})
        stop = {"stop": "end_turn", "tool_calls": "tool_use", "length": "max_tokens"}.get(finish, "other")
        if calls:
            stop = "tool_use"
        raw = None
    else:
        r = client.chat.completions.create(**req)
        blocks, stop = from_openai_choice(r.choices[0])
        u = r.usage
        raw = r
    cached = 0
    details = getattr(u, "prompt_tokens_details", None) if u is not None else None
    if details is not None:
        cached = getattr(details, "cached_tokens", 0) or 0
    usage = Usage(model="", input_tokens=((getattr(u, "prompt_tokens", 0) or 0) - cached),
                  output_tokens=getattr(u, "completion_tokens", 0) or 0, cache_read_tokens=cached)
    reported = getattr(u, "cost", None) if u is not None else None
    if reported is None and u is not None and getattr(u, "model_extra", None):
        reported = u.model_extra.get("cost")
    return Reply(blocks, stop, usage, effort_applied=applied, raw=raw), reported
