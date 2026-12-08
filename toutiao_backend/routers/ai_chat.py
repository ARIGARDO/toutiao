import os
from contextlib import AsyncExitStack
from typing import Literal

import httpx
from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import StreamingResponse
from pydantic import BaseModel, Field


router = APIRouter(prefix="/api/ai", tags=["ai"])
DASHSCOPE_BASE_URL = "https://dashscope.aliyuncs.com/compatible-mode/v1"
OLLAMA_BASE_URL = "http://127.0.0.1:11434/v1"
LOCAL_ORIGINS = {
    "http://127.0.0.1:5173",
    "http://localhost:5173",
    "http://127.0.0.1:8000",
    "http://localhost:8000",
}


class ChatMessage(BaseModel):
    role: Literal["user", "assistant"]
    content: str = Field(min_length=1)


class ChatRequest(BaseModel):
    messages: list[ChatMessage] = Field(min_length=1)


@router.post("/chat", response_class=StreamingResponse)
async def chat(payload: ChatRequest, request: Request):
    origin = request.headers.get("origin")
    if not request.client or request.client.host not in {"127.0.0.1", "::1"}:
        raise HTTPException(403, "AI 问答仅供本机开发使用。")
    if origin and origin not in LOCAL_ORIGINS:
        raise HTTPException(403, "请从本地项目前端打开 AI 问答。")

    provider = os.getenv("AI_PROVIDER", "dashscope").strip().lower()
    headers = {}
    if provider == "ollama":
        provider_name = "Ollama"
        base_url = OLLAMA_BASE_URL
        model = os.getenv("OLLAMA_MODEL", "").strip()
        if not model:
            raise HTTPException(503, "请在后端 .env 中设置 OLLAMA_MODEL，然后重启后端。")
    elif provider == "dashscope":
        provider_name = "百炼"
        base_url = os.getenv("DASHSCOPE_BASE_URL") or DASHSCOPE_BASE_URL
        model = os.getenv("DASHSCOPE_MODEL") or "qwen-plus"
        api_key = os.getenv("DASHSCOPE_API_KEY", "").strip()
        if not api_key:
            raise HTTPException(503, "请在后端 .env 中配置 DASHSCOPE_API_KEY，然后重启后端。")
        headers["Authorization"] = f"Bearer {api_key}"
    else:
        raise HTTPException(503, "请将后端 .env 中的 AI_PROVIDER 设置为 ollama 或 dashscope。")

    url = base_url.rstrip("/") + "/chat/completions"
    stack = AsyncExitStack()
    try:
        client = await stack.enter_async_context(httpx.AsyncClient(
            timeout=httpx.Timeout(60, connect=10), trust_env=provider != "ollama",
        ))
        upstream = await stack.enter_async_context(client.stream(
            "POST", url,
            headers=headers,
            json={"model": model, "messages": [message.model_dump() for message in payload.messages], "stream": True},
        ))
        if provider == "ollama" and upstream.status_code == 404:
            raise HTTPException(502, "Ollama 找不到配置的模型，请用 ollama list 核对 OLLAMA_MODEL。")
        if provider == "dashscope" and upstream.status_code == 401:
            raise HTTPException(502, "百炼拒绝了 API 密钥。请检查密钥及其对应的接入地域。")
        if upstream.status_code == 429:
            raise HTTPException(429, f"{provider_name} 请求受限，请稍后重试。")
        if not upstream.is_success:
            raise HTTPException(502, f"{provider_name} 请求失败（HTTP {upstream.status_code}），请检查模型配置。")
    except httpx.HTTPError as error:
        await stack.aclose()
        raise HTTPException(502, f"暂时无法连接 {provider_name}，请检查服务是否可用。") from error
    except BaseException:
        await stack.aclose()
        raise

    async def relay():
        async with stack:
            async for chunk in upstream.aiter_bytes():
                yield chunk

    return StreamingResponse(relay(), media_type="text/event-stream", headers={"Cache-Control": "no-cache"})
