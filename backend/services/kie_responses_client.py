"""GPT-6.2 Sol на Kie: другой адрес, не chat/completions.

POST /codex/v1/responses. В письмо не кладём temperature и max_tokens:
карточка их не принимает. reasoning.effort = low, чтобы песню не держать
на долгом размышлении. Поток выключен: нужен один готовый текст.
"""

from __future__ import annotations

from typing import Any

import requests

from backend.logger import log
from backend.settings import KIE_API_KEY, KIE_BASE


class KieResponsesClient:
    def __init__(self) -> None:
        self._base = (KIE_BASE or "https://api.kie.ai").rstrip("/")

    def complete(
        self,
        system_prompt: str,
        user_text: str,
        *,
        model: str,
        max_tokens: int = 400,
        temperature: float = 0.7,
        timeout: int = 120,
    ) -> str:
        del max_tokens, temperature
        if not KIE_API_KEY:
            raise RuntimeError("KIE_API_KEY is not configured")
        slug = (model or "").strip()
        if not slug:
            raise RuntimeError("Kie responses model is empty")
        prompt = (system_prompt or "").strip()
        ask = (user_text or "").strip()
        if prompt and ask:
            text = f"{prompt}\n\n{ask}"
        else:
            text = prompt or ask
        if not text:
            raise RuntimeError(f"Kie {slug} empty prompt")
        url = f"{self._base}/codex/v1/responses"
        headers = {
            "Authorization": f"Bearer {KIE_API_KEY}",
            "Content-Type": "application/json",
        }
        body: dict[str, Any] = {
            "model": slug,
            "stream": False,
            "reasoning": {"effort": "low"},
            "input": text,
        }
        response = requests.post(url, headers=headers, json=body, timeout=timeout)
        if response.status_code >= 400:
            raise RuntimeError(
                f"Kie {slug} error {response.status_code}: {response.text[:400]}"
            )
        try:
            data = response.json()
        except ValueError as exc:
            raise RuntimeError(f"Kie {slug} non-json response") from exc
        if not isinstance(data, dict):
            raise RuntimeError(f"Unexpected Kie response: {data!r}"[:500])
        if data.get("code") not in (None, 200):
            raise RuntimeError(f"Unexpected Kie response: {data!r}"[:500])
        error = data.get("error")
        if isinstance(error, dict):
            message = error.get("message") or error
            raise RuntimeError(f"Kie {slug} error: {message}")
        status = str(data.get("status") or "")
        answer = _extract_text(data)
        if not answer:
            raise RuntimeError(f"Unexpected Kie response: {data!r}"[:500])
        if status and status != "completed":
            raise RuntimeError(f"Kie {slug} status {status}")
        log.info("Kie/%s response received (%s chars)", slug, len(answer))
        return answer


def _extract_text(data: dict[str, Any]) -> str:
    output = data.get("output")
    if isinstance(output, str):
        return output.strip()
    if not isinstance(output, list):
        return ""
    parts: list[str] = []
    for item in output:
        if not isinstance(item, dict):
            continue
        if item.get("type") == "reasoning":
            continue
        content = item.get("content")
        if isinstance(content, str):
            parts.append(content)
            continue
        if not isinstance(content, list):
            continue
        for part in content:
            if not isinstance(part, dict):
                continue
            if part.get("type") not in (None, "output_text", "text"):
                continue
            if isinstance(part.get("text"), str):
                parts.append(part["text"])
    return "\n".join(piece.strip() for piece in parts if piece and piece.strip()).strip()
