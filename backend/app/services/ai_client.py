from __future__ import annotations

import base64
from contextlib import suppress
from io import BytesIO
from pathlib import Path
from typing import Any

from PIL import Image

try:
    from openai import APIConnectionError, APIStatusError, APITimeoutError, OpenAI
except Exception:  # pragma: no cover
    APIConnectionError = None
    APIStatusError = None
    APITimeoutError = None
    OpenAI = None


def chat_completion_once(
    config: dict,
    messages: list,
    model: str | None = None,
    max_tokens: int | None = 1024,
    timeout: int = 60,
    extra_body: dict | None = None,
) -> dict:
    return _chat_completion(config, messages, model, max_tokens, timeout, extra_body, stream=False)


def chat_completion_stream(
    config: dict,
    messages: list,
    model: str | None = None,
    max_tokens: int | None = 2048,
    timeout: int = 120,
    extra_body: dict | None = None,
) -> dict:
    return _chat_completion(config, messages, model, max_tokens, timeout, extra_body, stream=True)


def kimi_fast_extra_body(config: dict, model_name: str | None = None) -> dict | None:
    model = (model_name or config.get("text_model") or "").lower()
    base_url = (config.get("base_url") or "").lower()
    if "kimi-k2.6" in model or "kimi-k2.5" in model or ("moonshot" in base_url and model.startswith("kimi-k2")):
        return {"thinking": {"type": "disabled"}}
    return None


def guess_image_mime_type(image_path: str | Path) -> str:
    suffix = Path(image_path).suffix.lower()
    if suffix == ".png":
        return "image/png"
    if suffix in {".jpg", ".jpeg"}:
        return "image/jpeg"
    if suffix == ".webp":
        return "image/webp"
    if suffix == ".gif":
        return "image/gif"
    return "image/png"


def encode_image_to_data_url(image_path: str | Path) -> str:
    path = Path(image_path)
    data = path.read_bytes()
    try:
        with Image.open(BytesIO(data)) as image:
            mime_type = {"PNG": "image/png", "JPEG": "image/jpeg", "WEBP": "image/webp", "GIF": "image/gif"}.get(image.format)
            if not mime_type:
                raise ValueError("仅支持 PNG、JPEG、WEBP 或 GIF 截图。")
            image.verify()
        with Image.open(BytesIO(data)) as image:
            image.load()
    except Exception as exc:
        raise ValueError(f"截图文件损坏或格式不受支持：{path.name}") from exc
    encoded = base64.b64encode(data).decode("ascii")
    return f"data:{mime_type};base64,{encoded}"


def _chat_completion(
    config: dict,
    messages: list,
    model: str | None,
    max_tokens: int | None,
    timeout: int,
    extra_body: dict | None,
    stream: bool,
) -> dict:
    if OpenAI is None:
        return _failure("当前环境未安装通用兼容 API 客户端，请先安装后端依赖。", "dependency_error", "AI 客户端组件缺失。")

    base_url = str(config.get("base_url") or "").strip()
    api_key = str(config.get("api_key") or "").strip()
    selected_model = str(model or config.get("text_model") or "").strip()
    if not base_url or not api_key or not selected_model:
        return _failure("AI 配置缺少 Base URL、API Key 或模型名称。", "config_error", "AI 配置不完整。")

    client = None
    content_parts: list[str] = []
    chunk_count = 0
    finish_reason = None
    response_model = None
    response_id = None
    try:
        client = OpenAI(api_key=api_key, base_url=base_url.rstrip("/"), timeout=timeout)
        kwargs: dict[str, Any] = {"model": selected_model, "messages": messages, "stream": stream}
        if max_tokens is not None:
            kwargs["max_tokens"] = max_tokens
        if extra_body:
            kwargs["extra_body"] = extra_body

        if stream:
            response_stream = client.chat.completions.create(**kwargs)
            try:
                for chunk in response_stream:
                    chunk_count += 1
                    response_model = getattr(chunk, "model", None) or response_model
                    response_id = getattr(chunk, "id", None) or response_id
                    if not chunk.choices:
                        continue
                    choice = chunk.choices[0]
                    content = getattr(choice.delta, "content", None)
                    if content:
                        content_parts.append(str(content))
                    reason = getattr(choice, "finish_reason", None)
                    if reason is not None:
                        finish_reason = reason
            finally:
                if callable(getattr(response_stream, "close", None)):
                    with suppress(Exception):
                        response_stream.close()
            return _completed_response("".join(content_parts), {
                "stream": True, "chunk_count": chunk_count, "finish_reason": finish_reason,
                "model": response_model, "id": response_id,
            }, finish_reason)

        response = client.chat.completions.create(**kwargs)
        raw = response.model_dump() if hasattr(response, "model_dump") else response
        content = str(response.choices[0].message.content or "")
        return _completed_response(content, raw, getattr(response.choices[0], "finish_reason", None))
    except Exception as exc:
        result = _exception_to_failure(exc)
        if stream:
            result.update(content="".join(content_parts), raw={
                "stream": True, "chunk_count": chunk_count, "finish_reason": finish_reason,
                "model": response_model, "id": response_id,
            })
        return result
    finally:
        if callable(getattr(client, "close", None)):
            with suppress(Exception):
                client.close()


def _completed_response(content: str, raw: Any, finish_reason: str | None) -> dict:
    if finish_reason != "stop" or not content.strip():
        result = _failure(
            f"Incomplete AI response: finish_reason={finish_reason}",
            "incomplete_response",
            "AI 响应为空、被截断或未正常结束，请调整输出长度或模型后重试。",
        )
        result.update(content=content, raw=raw)
        return result
    return _success(content, raw)


def _success(content: str, raw: Any) -> dict:
    return {"ok": True, "content": content, "raw": raw, "error": "", "error_type": "", "user_message": "", "attempts": 1}


def _failure(error: str, error_type: str, user_message: str) -> dict:
    return {"ok": False, "content": "", "raw": None, "error": error, "error_type": error_type, "user_message": user_message, "attempts": 1}


def _exception_to_failure(exc: Exception) -> dict:
    if APITimeoutError is not None and isinstance(exc, APITimeoutError):
        return _failure(str(exc), "timeout", "AI 服务响应超时。建议稍后重试，或缩短报告文本后再试。")
    if APIConnectionError is not None and isinstance(exc, APIConnectionError):
        return _failure(str(exc), "connection_error", "无法连接 AI 服务，请检查网络、代理或服务商状态。")
    if APIStatusError is not None and isinstance(exc, APIStatusError):
        status = getattr(exc, "status_code", "")
        return _failure(str(exc), "http_error", f"AI 服务返回 HTTP 错误{status}，请检查模型名称、额度和接口地址。")
    if isinstance(exc, TimeoutError):
        return _failure(str(exc), "timeout", "AI 服务响应超时。")
    return _failure(str(exc), "unknown_error", "AI 请求发生未知错误。")
