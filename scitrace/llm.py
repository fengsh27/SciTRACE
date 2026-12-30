"""One LLM client for every LLM stage.

The gateway in ``.env.claude`` may speak the Anthropic Messages protocol, the OpenAI-compatible
chat protocol, or both. ``probe_gateway`` finds out; ``LLMClient`` hides the difference. Engines
never import this module: only the mapper, the citation parser and judge, the interpreter and the
verifier do (design doc 2.2). Numbers in findings are never taken from LLM output.

Rules enforced here:
- the API key is never logged or printed;
- every call appends a JSONL record (tokens, latency, protocol, stage) to the cost log;
- structured output is validated against a pydantic schema, with one retry on failure;
- a response that stopped for any reason other than a normal end is discarded.
"""

from __future__ import annotations

import json
import os
import re
import time
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, Literal, TypeVar

import httpx
from dotenv import dotenv_values
from pydantic import BaseModel, ValidationError

from scitrace.config import Effort, LLMConfig

T = TypeVar("T", bound=BaseModel)
Protocol = Literal["anthropic", "openai"]

ENV_KEYS = {
    "base_url": ("CATION_BASE_URL", "ANTHROPIC_BASE_URL", "SCITRACE_LLM_BASE_URL"),
    "api_key": ("CATION_API_KEY", "ANTHROPIC_API_KEY", "SCITRACE_LLM_API_KEY"),
    "model": ("CATION_MODEL", "SCITRACE_LLM_MODEL"),
}


class LLMError(RuntimeError):
    pass


class LLMUnavailable(LLMError):
    """Gateway not configured, not reachable, or LLM disabled by configuration."""


@dataclass(frozen=True)
class GatewayConfig:
    base_url: str
    api_key: str
    model: str

    @classmethod
    def from_env(cls, env_file: Path | str | None = ".env.claude") -> GatewayConfig:
        values: dict[str, str | None] = {}
        if env_file is not None and Path(env_file).exists():
            values.update(dotenv_values(env_file))
        values.update({k: v for k, v in os.environ.items() if k in _all_env_names()})

        def pick(field_name: str) -> str | None:
            for name in ENV_KEYS[field_name]:
                v = values.get(name)
                if v:
                    return v.strip()
            return None

        base_url, api_key, model = pick("base_url"), pick("api_key"), pick("model")
        missing = [
            k for k, v in (("base_url", base_url), ("api_key", api_key), ("model", model)) if not v
        ]
        if missing:
            raise LLMUnavailable(
                f"LLM gateway not configured: missing {', '.join(missing)} "
                f"(looked in {env_file} and the environment)"
            )
        assert base_url and api_key and model
        return cls(base_url=base_url.rstrip("/"), api_key=api_key, model=model)

    def redacted(self) -> dict[str, str]:
        return {"base_url": self.base_url, "model": self.model, "api_key": "***"}

    @property
    def anthropic_base_url(self) -> str:
        """The Anthropic SDK appends ``/v1/messages`` itself, so drop a trailing ``/v1``."""
        return self.base_url[:-3] if self.base_url.endswith("/v1") else self.base_url


def _all_env_names() -> set[str]:
    return {n for names in ENV_KEYS.values() for n in names}


@dataclass
class ProbeResult:
    reachable: bool
    models_status: int | None = None
    anthropic_messages: bool | None = None
    openai_chat: bool | None = None
    models: list[str] = field(default_factory=list)
    errors: dict[str, str] = field(default_factory=dict)

    @property
    def protocol(self) -> Protocol | None:
        if self.anthropic_messages:
            return "anthropic"
        if self.openai_chat:
            return "openai"
        return None


def _redact(text: str, secret: str) -> str:
    return text.replace(secret, "***") if secret else text


def probe_gateway(
    cfg: GatewayConfig, *, timeout: float = 20.0, transport: httpx.BaseTransport | None = None
) -> ProbeResult:
    """Three cheap requests: GET /models, a short Anthropic message, a short chat completion."""
    result = ProbeResult(reachable=False)
    headers_bearer = {"Authorization": f"Bearer {cfg.api_key}"}
    headers_anthropic = {
        **headers_bearer,
        "x-api-key": cfg.api_key,
        "anthropic-version": "2023-06-01",
        "content-type": "application/json",
    }
    with httpx.Client(timeout=timeout, transport=transport) as client:
        try:
            r = client.get(f"{cfg.base_url}/models", headers=headers_bearer)
            result.models_status = r.status_code
            result.reachable = r.status_code < 500
            if r.status_code == 200:
                data = r.json()
                items = data.get("data", data) if isinstance(data, dict) else data
                result.models = [m.get("id", "") for m in items if isinstance(m, dict)]
        except httpx.HTTPError as exc:
            result.errors["models"] = _redact(str(exc), cfg.api_key)

        body = {
            "model": cfg.model,
            "max_tokens": 8,
            "messages": [{"role": "user", "content": "Reply with the single word OK."}],
        }
        try:
            r = client.post(f"{cfg.base_url}/messages", headers=headers_anthropic, json=body)
            result.anthropic_messages = r.status_code == 200 and "content" in r.json()
            if r.status_code != 200:
                result.errors["messages"] = _redact(
                    f"HTTP {r.status_code}: {r.text[:300]}", cfg.api_key
                )
            result.reachable = result.reachable or r.status_code < 500
        except (httpx.HTTPError, ValueError) as exc:
            result.errors["messages"] = _redact(str(exc), cfg.api_key)
            result.anthropic_messages = False
        try:
            r = client.post(
                f"{cfg.base_url}/chat/completions",
                headers={**headers_bearer, "content-type": "application/json"},
                json=body,
            )
            result.openai_chat = r.status_code == 200 and "choices" in r.json()
            if r.status_code != 200:
                result.errors["chat"] = _redact(
                    f"HTTP {r.status_code}: {r.text[:300]}", cfg.api_key
                )
            result.reachable = result.reachable or r.status_code < 500
        except (httpx.HTTPError, ValueError) as exc:
            result.errors["chat"] = _redact(str(exc), cfg.api_key)
            result.openai_chat = False
    return result


@dataclass
class Usage:
    input_tokens: int = 0
    output_tokens: int = 0


_JSON_FENCE = re.compile(r"```(?:json)?\s*(.*?)\s*```", re.S)


def extract_json(text: str) -> str:
    """Return the JSON object text from a reply that may wrap it in a code fence or prose."""
    m = _JSON_FENCE.search(text)
    if m:
        return m.group(1)
    start, end = text.find("{"), text.rfind("}")
    if start >= 0 and end > start:
        return text[start : end + 1]
    return text


def schema_instruction(schema: type[BaseModel]) -> str:
    return (
        "Respond with a single JSON object and nothing else. It must validate against this "
        "JSON schema:\n" + json.dumps(schema.model_json_schema(), indent=None)
    )


class LLMClient:
    """Structured-output completions over whichever protocol the gateway serves."""

    def __init__(
        self,
        gateway: GatewayConfig,
        config: LLMConfig,
        *,
        protocol: Protocol | None = None,
        log_path: Path | str | None = None,
        transport: httpx.BaseTransport | None = None,
    ) -> None:
        self.gateway = gateway
        self.config = config
        self.log_path = Path(log_path) if log_path else None
        self._transport = transport
        if protocol is None:
            if config.protocol != "auto":
                protocol = config.protocol
            else:
                probe = probe_gateway(gateway, transport=transport)
                protocol = probe.protocol
                if protocol is None:
                    raise LLMUnavailable(
                        "gateway did not answer on /messages or /chat/completions: "
                        + json.dumps(probe.errors)
                    )
        self.protocol: Protocol = protocol
        self._anthropic: Any = None
        self.native_structured_outputs: bool | None = None  # learned on first call

    # -- public ---------------------------------------------------------------------

    def complete_structured(
        self,
        *,
        stage: str,
        system: str,
        user: str,
        schema: type[T],
        effort: Effort = "medium",
        max_tokens: int | None = None,
    ) -> T:
        """Return a validated ``schema`` instance. One retry with the validation error fed back."""
        max_tokens = max_tokens or self.config.max_tokens
        attempt_user = user
        last_error: Exception | None = None
        for attempt in (1, 2):
            t0 = time.perf_counter()
            try:
                if self.protocol == "anthropic":
                    text, usage = self._anthropic_call(
                        system, attempt_user, schema, effort, max_tokens
                    )
                else:
                    text, usage = self._openai_call(
                        system, attempt_user, schema, effort, max_tokens
                    )
                parsed = schema.model_validate_json(extract_json(text))
                self._log(stage, usage, time.perf_counter() - t0, ok=True, attempt=attempt)
                return parsed
            except (ValidationError, ValueError, LLMError) as exc:
                last_error = exc
                self._log(
                    stage,
                    Usage(),
                    time.perf_counter() - t0,
                    ok=False,
                    attempt=attempt,
                    error=str(exc)[:500],
                )
                attempt_user = (
                    f"{user}\n\nYour previous reply did not validate against the schema:\n"
                    f"{str(exc)[:1500]}\nReturn only a corrected JSON object."
                )
        raise LLMError(f"structured completion failed for stage {stage}: {last_error}")

    def run_tools(
        self,
        *,
        stage: str,
        system: str,
        user: str,
        tools: list[dict[str, Any]],
        handler: Any,
        effort: Effort = "high",
        max_turns: int = 6,
        max_tokens: int | None = None,
    ) -> tuple[str, list[dict[str, Any]]]:
        """Tool-use loop over read-only tools. ``handler(name, args) -> str`` runs a tool.
        Returns the model's final text and the transcript of tool calls. Anthropic protocol
        uses native tool use; the OpenAI-compatible protocol uses function calling."""
        max_tokens = max_tokens or self.config.max_tokens
        t0 = time.perf_counter()
        transcript: list[dict[str, Any]] = []
        total = Usage()
        try:
            if self.protocol == "anthropic":
                text = self._anthropic_tools(
                    system, user, tools, handler, effort, max_turns, max_tokens, transcript, total
                )
            else:
                text = self._openai_tools(
                    system, user, tools, handler, effort, max_turns, max_tokens, transcript, total
                )
        except LLMError:
            self._log(stage, total, time.perf_counter() - t0, ok=False, turns=len(transcript))
            raise
        self._log(stage, total, time.perf_counter() - t0, ok=True, turns=len(transcript))
        return text, transcript

    def _anthropic_tools(
        self, system, user, tools, handler, effort, max_turns, max_tokens, transcript, total
    ) -> str:
        import anthropic

        client = self._anthropic_client()
        messages: list[dict[str, Any]] = [{"role": "user", "content": user}]
        final_text = ""
        for _turn in range(max_turns + 1):
            kwargs: dict[str, Any] = dict(
                model=self.gateway.model,
                max_tokens=max_tokens,
                system=system,
                messages=messages,
                tools=tools,
            )
            try:
                resp = client.messages.create(**kwargs, output_config={"effort": effort})
            except anthropic.BadRequestError:
                try:
                    resp = client.messages.create(**kwargs)
                except anthropic.APIError as exc:
                    raise LLMError(str(exc)) from exc
            except anthropic.APIError as exc:
                raise LLMError(str(exc)) from exc
            u = _usage(resp)
            total.input_tokens += u.input_tokens
            total.output_tokens += u.output_tokens
            final_text = _text_of(resp) or final_text
            uses = [b for b in resp.content if getattr(b, "type", None) == "tool_use"]
            if resp.stop_reason != "tool_use" or not uses:
                break
            messages.append({"role": "assistant", "content": resp.content})
            results = []
            for b in uses:
                args = dict(b.input) if isinstance(b.input, dict) else {}
                out = handler(b.name, args)
                transcript.append({"tool": b.name, "args": args, "result": out[:2000]})
                results.append({"type": "tool_result", "tool_use_id": b.id, "content": out})
            messages.append({"role": "user", "content": results})
        return final_text

    def _openai_tools(
        self, system, user, tools, handler, effort, max_turns, max_tokens, transcript, total
    ) -> str:
        headers = {
            "Authorization": f"Bearer {self.gateway.api_key}",
            "content-type": "application/json",
        }
        oa_tools = [
            {
                "type": "function",
                "function": {
                    "name": t["name"],
                    "description": t["description"],
                    "parameters": t["input_schema"],
                },
            }
            for t in tools
        ]
        messages: list[dict[str, Any]] = [
            {"role": "system", "content": system},
            {"role": "user", "content": user},
        ]
        final_text = ""
        with httpx.Client(timeout=self.config.timeout_s, transport=self._transport) as client:
            for _turn in range(max_turns + 1):
                body = {
                    "model": self.gateway.model,
                    "max_tokens": max_tokens,
                    "messages": messages,
                    "tools": oa_tools,
                }
                r = client.post(
                    f"{self.gateway.base_url}/chat/completions", headers=headers, json=body
                )
                if r.status_code != 200:
                    raise LLMError(
                        f"HTTP {r.status_code}: {_redact(r.text[:300], self.gateway.api_key)}"
                    )
                data = r.json()
                usage = data.get("usage", {})
                total.input_tokens += usage.get("prompt_tokens", 0)
                total.output_tokens += usage.get("completion_tokens", 0)
                msg = data["choices"][0]["message"]
                final_text = msg.get("content") or final_text
                calls = msg.get("tool_calls") or []
                if not calls:
                    break
                messages.append(msg)
                for c in calls:
                    fn = c["function"]
                    try:
                        args = json.loads(fn.get("arguments") or "{}")
                    except ValueError:
                        args = {}
                    out = handler(fn["name"], args)
                    transcript.append({"tool": fn["name"], "args": args, "result": out[:2000]})
                    messages.append({"role": "tool", "tool_call_id": c["id"], "content": out})
        return final_text

    # -- anthropic protocol ---------------------------------------------------------

    def _anthropic_client(self) -> Any:
        if self._anthropic is None:
            import anthropic

            self._anthropic = anthropic.Anthropic(
                base_url=self.gateway.anthropic_base_url,
                api_key=self.gateway.api_key,
                timeout=self.config.timeout_s,
                max_retries=2,
            )
        return self._anthropic

    def _anthropic_call(
        self, system: str, user: str, schema: type[BaseModel], effort: Effort, max_tokens: int
    ) -> tuple[str, Usage]:
        import anthropic

        client = self._anthropic_client()
        messages = [{"role": "user", "content": user}]
        if self.native_structured_outputs is not False:
            try:
                resp = client.messages.parse(
                    model=self.gateway.model,
                    max_tokens=max_tokens,
                    system=system,
                    messages=messages,
                    output_format=schema,
                    output_config={"effort": effort},
                )
                self.native_structured_outputs = True
                if resp.stop_reason != "end_turn":
                    raise LLMError(f"no usable output: stop_reason={resp.stop_reason}")
                if resp.parsed_output is not None:
                    return resp.parsed_output.model_dump_json(), _usage(resp)
                return _text_of(resp), _usage(resp)
            except anthropic.BadRequestError as exc:
                # Proxy or model rejected output_config.format: fall back to a prompt-level schema.
                self.native_structured_outputs = False
                if "output" not in str(exc).lower() and "format" not in str(exc).lower():
                    raise LLMError(str(exc)) from exc
        try:
            resp = client.messages.create(
                model=self.gateway.model,
                max_tokens=max_tokens,
                system=f"{system}\n\n{schema_instruction(schema)}",
                messages=messages,
                output_config={"effort": effort},
            )
        except anthropic.BadRequestError:
            resp = client.messages.create(
                model=self.gateway.model,
                max_tokens=max_tokens,
                system=f"{system}\n\n{schema_instruction(schema)}",
                messages=messages,
            )
        except anthropic.APIError as exc:
            raise LLMError(str(exc)) from exc
        if resp.stop_reason not in ("end_turn", "stop_sequence"):
            raise LLMError(f"no usable output: stop_reason={resp.stop_reason}")
        return _text_of(resp), _usage(resp)

    # -- openai-compatible protocol -------------------------------------------------

    def _openai_call(
        self, system: str, user: str, schema: type[BaseModel], effort: Effort, max_tokens: int
    ) -> tuple[str, Usage]:
        headers = {
            "Authorization": f"Bearer {self.gateway.api_key}",
            "content-type": "application/json",
        }
        base_body: dict[str, Any] = {
            "model": self.gateway.model,
            "max_tokens": max_tokens,
            "messages": [
                {"role": "system", "content": f"{system}\n\n{schema_instruction(schema)}"},
                {"role": "user", "content": user},
            ],
        }
        bodies: list[dict[str, Any]] = []
        if self.native_structured_outputs is not False:
            bodies.append(
                {
                    **base_body,
                    "reasoning_effort": effort,
                    "response_format": {
                        "type": "json_schema",
                        "json_schema": {
                            "name": schema.__name__,
                            "schema": schema.model_json_schema(),
                        },
                    },
                }
            )
        bodies.append({**base_body, "response_format": {"type": "json_object"}})
        bodies.append(base_body)
        with httpx.Client(timeout=self.config.timeout_s, transport=self._transport) as client:
            last: str = ""
            for i, body in enumerate(bodies):
                r = client.post(
                    f"{self.gateway.base_url}/chat/completions", headers=headers, json=body
                )
                if r.status_code == 400 and i < len(bodies) - 1:
                    if i == 0:
                        self.native_structured_outputs = False
                    last = _redact(r.text[:300], self.gateway.api_key)
                    continue
                if r.status_code != 200:
                    raise LLMError(
                        f"HTTP {r.status_code}: {_redact(r.text[:300], self.gateway.api_key)}"
                    )
                data = r.json()
                choice = data["choices"][0]
                if choice.get("finish_reason") not in (None, "stop"):
                    raise LLMError(f"no usable output: finish_reason={choice.get('finish_reason')}")
                if i == 0:
                    self.native_structured_outputs = True
                usage = data.get("usage", {})
                return choice["message"]["content"], Usage(
                    usage.get("prompt_tokens", 0), usage.get("completion_tokens", 0)
                )
        raise LLMError(f"all request shapes rejected: {last}")

    # -- logging --------------------------------------------------------------------

    def _log(self, stage: str, usage: Usage, latency: float, **extra: Any) -> None:
        if self.log_path is None:
            return
        record = {
            "ts": datetime.now(UTC).isoformat(),
            "stage": stage,
            "model": self.gateway.model,
            "protocol": self.protocol,
            "input_tokens": usage.input_tokens,
            "output_tokens": usage.output_tokens,
            "latency_s": round(latency, 3),
            **extra,
        }
        self.log_path.parent.mkdir(parents=True, exist_ok=True)
        with self.log_path.open("a") as fh:
            fh.write(json.dumps(record) + "\n")


def _text_of(resp: Any) -> str:
    return "".join(b.text for b in resp.content if getattr(b, "type", None) == "text")


def _usage(resp: Any) -> Usage:
    u = getattr(resp, "usage", None)
    return Usage(getattr(u, "input_tokens", 0) or 0, getattr(u, "output_tokens", 0) or 0)


def make_client(config: LLMConfig, *, log_path: Path | str | None = None) -> LLMClient | None:
    """None when the LLM is disabled; raises LLMUnavailable when enabled but unusable."""
    if not config.enabled:
        return None
    gateway = GatewayConfig.from_env(config.env_file)
    return LLMClient(gateway, config, log_path=log_path)
