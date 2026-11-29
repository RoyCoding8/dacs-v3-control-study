"""OpenAI-compatible client wrapper with retries and syntax-repair turns."""

from __future__ import annotations

import re
import time
from typing import Any, Dict, List, Optional, Tuple

from openai import OpenAI
from tenacity import retry, retry_if_exception_type, stop_after_attempt, wait_exponential

from .config import RunConfig
from .scoring import extract_json_action

FORMAT_RETRY_PROMPT = (
    "FORMAT ERROR: Respond with ONLY one valid JSON object matching the action schema. "
    "No prose or markdown."
)


class LLMClient:
    def __init__(self, config: RunConfig) -> None:
        self.config = config
        self._client = OpenAI(base_url=config.base_url, api_key=config.api_key)

    @retry(
        reraise=True,
        stop=stop_after_attempt(4),
        wait=wait_exponential(multiplier=1.5, min=2, max=20),
        retry=retry_if_exception_type(Exception),
    )
    def _raw_chat_call(self, model: str, messages: List[Dict[str, str]]) -> Any:
        common = {
            "model": model,
            "messages": messages,
            "temperature": self.config.temperature,
            "max_tokens": self.config.max_tokens,
            "timeout": self.config.request_timeout_s,
        }
        if self.config.reasoning_effort:
            common["extra_body"] = {"reasoning_effort": self.config.reasoning_effort}
        return self._client.chat.completions.create(**common)

    def call_model(self, model: str, messages: List[Dict[str, str]]) -> Dict[str, Any]:
        t0 = time.time()
        try:
            resp = self._raw_chat_call(model, messages)
            latency = round(time.time() - t0, 3)
            msg = resp.choices[0].message
            raw_content = msg.content or ""
            content = raw_content.strip()
            reasoning = getattr(msg, "reasoning_content", None) or getattr(msg, "reasoning", None) or ""
            if not reasoning and "<think>" in content:
                match = re.search(r"<think>(.*?)</think>", content, re.S)
                if match:
                    reasoning = match.group(1).strip()
                    content = re.sub(r"<think>.*?</think>", "", content, flags=re.S).strip()
            usage = resp.usage.model_dump() if getattr(resp, "usage", None) else None
            return {
                "ok": True,
                "content": content,
                "raw_content": raw_content,
                "request_messages": [dict(m) for m in messages],
                "reasoning": reasoning,
                "reasoning_chars": len(reasoning),
                "reasoning_excerpt": reasoning[:600] if reasoning else "",
                "fake_result_hallucination": "<result>" in content or "</result>" in content,
                "model_returned": getattr(resp, "model", model),
                "usage": usage,
                "latency_s": latency,
                "error": None,
            }
        except Exception as exc:
            return {
                "ok": False,
                "content": "",
                "raw_content": "",
                "request_messages": [dict(m) for m in messages],
                "reasoning": "",
                "reasoning_chars": 0,
                "reasoning_excerpt": "",
                "fake_result_hallucination": False,
                "model_returned": model,
                "usage": None,
                "latency_s": round(time.time() - t0, 3),
                "error": f"{type(exc).__name__}: {exc}",
            }

    def step_with_syntax_retry(
        self,
        model: str,
        messages: List[Dict[str, str]],
    ) -> Tuple[Dict[str, Any], Optional[Dict[str, Any]], bool, Optional[str], bool]:
        res = self.call_model(model, messages)
        if not res["ok"]:
            return res, None, False, res["error"], False

        act, strict, err = extract_json_action(res["content"])
        if act is not None:
            return res, act, strict, None, False

        retry_msgs = messages + [
            {"role": "assistant", "content": res["content"]},
            {"role": "user", "content": FORMAT_RETRY_PROMPT},
        ]
        res2 = self.call_model(model, retry_msgs)
        res2["syntax_retry_response"] = res
        res2["fake_result_hallucination"] = res["fake_result_hallucination"] or res2["fake_result_hallucination"]
        if not res2["ok"]:
            return res2, None, False, res2["error"], True

        act2, strict2, err2 = extract_json_action(res2["content"])
        return res2, act2, strict2, err2, True
