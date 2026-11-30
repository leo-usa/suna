"""OpenRouter helpers for sticky routing and generation usage backfill."""

from __future__ import annotations

import asyncio
from typing import Any, Dict, Optional

from core.services.http_client import get_http_client
from core.utils.config import config
from core.utils.logger import logger


def is_openrouter_generation_id(generation_id: Optional[str]) -> bool:
    return bool(generation_id) and str(generation_id).startswith("gen-")


async def fetch_generation(generation_id: str, *, retries: int = 1) -> Optional[Dict[str, Any]]:
    """Fetch OpenRouter generation metadata, including native cache token counts.

    Streaming chat completions often omit ``prompt_tokens_details``. The
    generation endpoint still reports ``native_tokens_cached`` after the
    request completes.
    """
    if not is_openrouter_generation_id(generation_id):
        return None

    api_key = getattr(config, "OPENROUTER_API_KEY", None)
    if not api_key:
        return None

    base = getattr(config, "OPENROUTER_API_BASE", None) or "https://openrouter.ai/api/v1"
    url = f"{base.rstrip('/')}/generation"
    headers = {"Authorization": f"Bearer {api_key}"}

    for attempt in range(retries + 1):
        try:
            async with get_http_client() as client:
                response = await client.get(
                    url,
                    params={"id": generation_id},
                    headers=headers,
                    timeout=10.0,
                )
            if response.status_code == 404 and attempt < retries:
                await asyncio.sleep(0.5)
                continue
            if response.status_code != 200:
                logger.debug(
                    f"[OpenRouter] generation {generation_id} fetch status={response.status_code}"
                )
                return None
            payload = response.json()
            data = payload.get("data") if isinstance(payload, dict) else None
            return data if isinstance(data, dict) else None
        except Exception as e:
            logger.debug(f"[OpenRouter] generation fetch failed for {generation_id}: {e}")
            if attempt < retries:
                await asyncio.sleep(0.5)
                continue
            return None
    return None


def cache_tokens_from_generation(data: Optional[Dict[str, Any]]) -> Dict[str, int]:
    """Map generation metadata into cache read/write token counts."""
    if not data:
        return {"cached_tokens": 0, "cache_write_tokens": 0}

    cached = int(
        data.get("native_tokens_cached")
        or data.get("cached_tokens")
        or 0
    )
    # Generation API historically exposes reads more reliably than writes.
    write = int(
        data.get("native_tokens_cache_write")
        or data.get("cache_write_tokens")
        or data.get("native_tokens_cache_creation")
        or 0
    )
    return {"cached_tokens": cached, "cache_write_tokens": write}
