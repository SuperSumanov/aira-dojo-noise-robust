"""OpenAI-compatible LLM client supporting both Qwen3 XML tool calling and native OpenAI tools."""

from __future__ import annotations

import json
import logging
import re
import time
import uuid
from dataclasses import dataclass, field
from typing import Any
from urllib.parse import urlparse

import httpx
from openai import APIConnectionError, APIStatusError, APITimeoutError, OpenAI

from .config import LLMConfig

log = logging.getLogger(__name__)

_TOOL_CALL_RE = re.compile(r"<tool_call>\s*(.*?)\s*</tool_call>", re.DOTALL)
_QWEN_FN_RE = re.compile(r"<function=([^>\s]+)>\s*(.*?)\s*</function>", re.DOTALL)
_QWEN_PARAM_RE = re.compile(r"<parameter=([^>\s]+)>\s*(.*?)\s*</parameter>", re.DOTALL)


@dataclass
class ToolCall:
    id: str
    name: str
    arguments: str


@dataclass
class LLMResponse:
    content: str
    reasoning_content: str | None
    tool_calls: list[ToolCall]
    finish_reason: str
    prompt_tokens: int
    completion_tokens: int
    total_tokens: int
    assistant_message: dict[str, Any]
    duration_s: float
    raw_extra: dict[str, Any] = field(default_factory=dict)


def _is_local_url(url: str) -> bool:
    host = (urlparse(url).hostname or "").lower()
    return host in {"127.0.0.1", "localhost", "::1"}


def _split_thinking(text: str) -> tuple[str | None, str]:
    """Separate Qwen3 thinking trace before </think> from visible output."""
    if "</think>" not in text:
        return None, text
    before, after = text.split("</think>", 1)
    before = before.removeprefix("<think>").strip()
    return before or None, after.strip()


def _parse_qwen_xml_tool_calls(visible_text: str) -> list[ToolCall]:
    calls: list[ToolCall] = []
    for match in _TOOL_CALL_RE.finditer(visible_text):
        raw_block = match.group(1).strip()
        # Format 1: JSON object inside <tool_call>...</tool_call>
        try:
            obj = json.loads(raw_block)
            if isinstance(obj, dict) and isinstance(obj.get("name"), str):
                args = obj.get("arguments", {})
                arg_str = args if isinstance(args, str) else json.dumps(args, ensure_ascii=False)
                calls.append(
                    ToolCall(
                        id=f"call_{uuid.uuid4().hex[:12]}",
                        name=obj["name"],
                        arguments=arg_str,
                    )
                )
                continue
        except json.JSONDecodeError:
            pass

        # Format 2: Qwen3-Coder <function=name><parameter=k>v</parameter></function>
        fn_match = _QWEN_FN_RE.search(raw_block)
        if fn_match:
            fn_name = fn_match.group(1).strip()
            params: dict[str, Any] = {}
            for pm in _QWEN_PARAM_RE.finditer(fn_match.group(2)):
                key = pm.group(1).strip()
                val_raw = pm.group(2)
                if val_raw.startswith("\n"):
                    val_raw = val_raw[1:]
                if val_raw.endswith("\n"):
                    val_raw = val_raw[:-1]
                val_stripped = val_raw.strip()
                if val_stripped in {"true", "false", "null"} or (
                    val_stripped and val_stripped[0] in "[{0123456789-"
                ):
                    try:
                        params[key] = json.loads(val_stripped)
                    except json.JSONDecodeError:
                        params[key] = val_raw
                else:
                    params[key] = val_raw
            calls.append(
                ToolCall(
                    id=f"call_{uuid.uuid4().hex[:12]}",
                    name=fn_name,
                    arguments=json.dumps(params, ensure_ascii=False),
                )
            )
    return calls


def _format_qwen_tools_block(
    tools: list[dict[str, Any]],
    tool_choice: str | dict[str, Any] | None = None,
) -> str:
    """Format tool definitions in Qwen3-Coder's native XML function/parameter schema."""
    tool_blocks: list[str] = []
    for t in tools:
        fn = t["function"]
        props = fn.get("parameters", {}).get("properties", {})
        required = set(fn.get("parameters", {}).get("required", []))
        param_lines: list[str] = []
        for pname, pspec in props.items():
            ptype = pspec.get("type", "string")
            pdesc = pspec.get("description", "")
            req_tag = " (required)" if pname in required else ""
            param_lines.append(
                f"<parameter>\n<name>{pname}</name>\n<type>{ptype}</type>\n"
                f"<description>{pdesc}{req_tag}</description>\n</parameter>"
            )
        params_xml = "\n".join(param_lines)
        tool_blocks.append(
            f"<function>\n<name>{fn['name']}</name>\n<description>{fn.get('description', '')}</description>\n"
            f"<parameters>\n{params_xml}\n</parameters>\n</function>"
        )

    lines = [
        "\n\n# Tools\n",
        "You have access to the following functions:\n\n",
        "<tools>\n",
        "\n".join(tool_blocks),
        "\n</tools>\n\n",
        "If you choose to call a function ONLY reply in the following format with NO suffix:\n",
        "<tool_call>\n",
        "<function=example_function_name>\n",
        "<parameter=example_parameter_1>\n",
        "value_1\n",
        "</parameter>\n",
        "<parameter=example_parameter_2>\n",
        "This is the value for the second parameter\n",
        "that can span\n",
        "multiple lines\n",
        "</parameter>\n",
        "</function>\n",
        "</tool_call>\n\n",
        "Reminder:\n",
        "- Function calls MUST follow the specified format: an inner <function=...></function> block must be nested within <tool_call></tool_call> XML tags.\n",
        "- Required parameters MUST be specified.\n",
        "- You may provide optional reasoning before the tool call, but NOT after.\n",
    ]
    if isinstance(tool_choice, dict) and tool_choice.get("type") == "function":
        fn_name = tool_choice["function"]["name"]
        lines.append(f"\nYou MUST call `{fn_name}` now using the <tool_call><function={fn_name}>...</function></tool_call> format.")
    return "".join(lines)


def _to_qwen_xml_wire_messages(
    messages: list[dict[str, Any]],
    tools: list[dict[str, Any]] | None,
    tool_choice: str | dict[str, Any] | None,
) -> list[dict[str, Any]]:
    """Translate internal OpenAI-style messages (with role='tool' / tool_calls) into Qwen3-Coder XML wire format."""
    wire: list[dict[str, Any]] = []
    tools_block = _format_qwen_tools_block(tools, tool_choice) if tools else ""
    injected_tools = False

    for msg in messages:
        role = msg["role"]
        if role == "system":
            content = str(msg.get("content") or "")
            if tools_block and not injected_tools:
                content = content + tools_block
                injected_tools = True
            wire.append({"role": "system", "content": content})
        elif role == "assistant":
            text = str(msg.get("content") or "")
            tcs = msg.get("tool_calls") or []
            if tcs and "<tool_call>" not in text:
                blocks = []
                for tc in tcs:
                    fn = tc["function"]
                    try:
                        parsed_args = json.loads(fn["arguments"]) if isinstance(fn["arguments"], str) else fn["arguments"]
                    except json.JSONDecodeError:
                        parsed_args = {}
                    param_xml = []
                    if isinstance(parsed_args, dict):
                        for k, v in parsed_args.items():
                            v_str = v if isinstance(v, str) else json.dumps(v, ensure_ascii=False)
                            param_xml.append(f"<parameter={k}>\n{v_str}\n</parameter>")
                    inner = "\n".join(param_xml)
                    blocks.append(f"<tool_call>\n<function={fn['name']}>\n{inner}\n</function>\n</tool_call>")
                text = (text + "\n" + "\n".join(blocks)).strip()
            wire.append({"role": "assistant", "content": text})
        elif role == "tool":
            obs = f"<tool_response>\n{msg.get('content', '')}\n</tool_response>"
            # Merge consecutive tool responses into a single user message for clean alternation.
            if wire and wire[-1]["role"] == "user" and isinstance(wire[-1]["content"], str) and wire[-1]["content"].startswith("<tool_response>"):
                wire[-1]["content"] = wire[-1]["content"] + "\n" + obs
            else:
                wire.append({"role": "user", "content": obs})
        else:
            wire.append({"role": role, "content": msg.get("content", "")})

    if tools_block and not injected_tools:
        wire.insert(0, {"role": "system", "content": tools_block.strip()})
    return wire


class OpenAIChatClient:
    """Thin wrapper over OpenAI chat completions for local vLLM or remote endpoints."""

    def __init__(self, cfg: LLMConfig) -> None:
        self.cfg = cfg
        http_client = httpx.Client(
            trust_env=not _is_local_url(cfg.base_url),
            timeout=httpx.Timeout(cfg.timeout_s, connect=30.0),
        )
        self._client = OpenAI(
            base_url=cfg.base_url,
            api_key=cfg.api_key or "EMPTY",
            http_client=http_client,
            max_retries=0,
        )

    def chat(
        self,
        *,
        messages: list[dict[str, Any]],
        max_tokens: int,
        tools: list[dict[str, Any]] | None = None,
        tool_choice: str | dict[str, Any] | None = None,
        temperature: float | None = None,
        timeout_s: float | None = None,
        max_retries: int = 5,
    ) -> LLMResponse:
        use_xml = self.cfg.tool_mode == "qwen_xml"
        wire_messages = (
            _to_qwen_xml_wire_messages(messages, tools, tool_choice) if use_xml else messages
        )

        kwargs: dict[str, Any] = {
            "model": self.cfg.model,
            "messages": wire_messages,
            "max_tokens": max_tokens,
            "temperature": self.cfg.temperature if temperature is None else temperature,
            "top_p": self.cfg.top_p,
        }
        if not use_xml and tools:
            kwargs["tools"] = tools
            if tool_choice is not None:
                kwargs["tool_choice"] = tool_choice
        extra_body = dict(self.cfg.extra_body)
        if self.cfg.reasoning_effort:
            ctk = dict(extra_body.get("chat_template_kwargs") or {})
            ctk.setdefault("enable_thinking", True)
            ctk.setdefault("reasoning_effort", self.cfg.reasoning_effort)
            extra_body["chat_template_kwargs"] = ctk
        if extra_body:
            kwargs["extra_body"] = extra_body
        if timeout_s is not None:
            kwargs["timeout"] = timeout_s

        last_exc: Exception | None = None
        start = time.monotonic()
        for attempt in range(max_retries):
            try:
                resp = self._client.chat.completions.create(**kwargs)
                break
            except (APIConnectionError, APITimeoutError, APIStatusError) as exc:
                last_exc = exc
                status = getattr(exc, "status_code", None)
                if status is not None and 400 <= status < 500 and status != 429:
                    raise
                if attempt + 1 >= max_retries:
                    raise
                backoff = (30.0, 90.0, 180.0, 180.0)
                sleep_s = backoff[min(attempt, len(backoff) - 1)]
                log.warning("LLM call failed (%s), retrying in %.1fs (attempt %d/%d)...", exc, sleep_s, attempt + 1, max_retries)
                time.sleep(sleep_s)
        else:
            assert last_exc is not None
            raise last_exc

        duration_s = round(time.monotonic() - start, 3)
        choice = resp.choices[0]
        msg = choice.message
        raw_content = msg.content or ""
        reasoning_content = getattr(msg, "reasoning_content", None)
        if reasoning_content is None and msg.model_extra:
            reasoning_content = msg.model_extra.get("reasoning_content") or msg.model_extra.get("reasoning")

        if reasoning_content is None:
            parsed_reasoning, visible_content = _split_thinking(raw_content)
            reasoning_content = parsed_reasoning
        else:
            visible_content = raw_content

        tool_calls: list[ToolCall] = []
        raw_tool_calls: list[dict[str, Any]] = []
        if msg.tool_calls:
            for tc in msg.tool_calls:
                tool_calls.append(
                    ToolCall(
                        id=tc.id,
                        name=tc.function.name,
                        arguments=tc.function.arguments or "{}",
                    )
                )
                raw_tool_calls.append(
                    {
                        "id": tc.id,
                        "type": "function",
                        "function": {
                            "name": tc.function.name,
                            "arguments": tc.function.arguments or "{}",
                        },
                    }
                )
        elif use_xml and tools:
            tool_calls = _parse_qwen_xml_tool_calls(visible_content)
            for tc in tool_calls:
                raw_tool_calls.append(
                    {
                        "id": tc.id,
                        "type": "function",
                        "function": {
                            "name": tc.name,
                            "arguments": tc.arguments,
                        },
                    }
                )

        # Preserve full raw content (including <think>...</think>) within the active segment
        # for interleaved thinking and vLLM prefix cache hits; cleared automatically on compact.
        history_content = raw_content if self.cfg.preserve_thinking else visible_content
        assistant_message: dict[str, Any] = {"role": "assistant", "content": history_content}
        if raw_tool_calls:
            assistant_message["tool_calls"] = raw_tool_calls

        usage = resp.usage
        prompt_tokens = int(usage.prompt_tokens) if usage and usage.prompt_tokens is not None else 0
        completion_tokens = int(usage.completion_tokens) if usage and usage.completion_tokens is not None else 0
        total_tokens = int(usage.total_tokens) if usage and usage.total_tokens is not None else (
            prompt_tokens + completion_tokens
        )

        raw_extra: dict[str, Any] = {}
        if choice.model_extra:
            for key in ("token_ids", "prompt_token_ids"):
                if key in choice.model_extra:
                    raw_extra[key] = choice.model_extra[key]
        if resp.model_extra and "prompt_token_ids" in resp.model_extra:
            raw_extra["prompt_token_ids"] = resp.model_extra["prompt_token_ids"]
        if choice.logprobs is not None:
            raw_extra["logprobs"] = choice.logprobs.model_dump()

        return LLMResponse(
            content=visible_content,
            reasoning_content=reasoning_content,
            tool_calls=tool_calls,
            finish_reason=choice.finish_reason or "stop",
            prompt_tokens=prompt_tokens,
            completion_tokens=completion_tokens,
            total_tokens=total_tokens,
            assistant_message=assistant_message,
            duration_s=duration_s,
            raw_extra=raw_extra,
        )
