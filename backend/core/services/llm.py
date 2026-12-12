from typing import Union, Dict, Any, Optional, AsyncGenerator, List
import os
import json
import asyncio

os.environ.setdefault("AIOHTTP_CONNECTOR_LIMIT", "0")
os.environ.setdefault("AIOHTTP_CONNECTOR_LIMIT_PER_HOST", "0")

import litellm
from litellm.files.main import ModelResponse
from core.utils.logger import logger
from core.utils.config import config
from core.utils.llm_debugger import llm_debug
from core.agentpress.error_processor import ErrorProcessor

litellm.modify_params = True
litellm.drop_params = True

litellm.set_verbose = False
import logging
logging.getLogger("LiteLLM").setLevel(logging.WARNING)
logging.getLogger("litellm").setLevel(logging.WARNING)

litellm.num_retries = int(os.environ.get("LITELLM_NUM_RETRIES", 1))
litellm.request_timeout = 1800
litellm.stream_timeout = int(os.environ.get("LITELLM_STREAM_TIMEOUT", 300))

from litellm.integrations.custom_logger import CustomLogger

class LLMTimingCallback(CustomLogger):
    
    def __init__(self):
        super().__init__()
        self._retry_counts = {}
    
    def log_pre_api_call(self, model, messages, kwargs):
        litellm_params = kwargs.get("litellm_params") or {}
        metadata = litellm_params.get("metadata") if isinstance(litellm_params, dict) else {}
        if metadata is None:
            metadata = {}
        
        retry_count = metadata.get("_litellm_retry_count", 0) if isinstance(metadata, dict) else 0
        if retry_count > 0:
            logger.warning(f"[LLM] RETRY #{retry_count} for {model}")
    
    def log_post_api_call(self, kwargs, response_obj, start_time, end_time):
        pass
    
    def log_success_event(self, kwargs, response_obj, start_time, end_time):
        try:
            duration = (end_time - start_time).total_seconds()
            if duration > 30.0:
                model = kwargs.get("model", "unknown")
                logger.warning(f"[LLM] SLOW: {model} took {duration:.2f}s")
        except:
            pass
    
    def log_failure_event(self, kwargs, response_obj, start_time, end_time):
        model = kwargs.get("model", "unknown")
        try:
            duration = (end_time - start_time).total_seconds()
        except:
            duration = 0
        
        exception = kwargs.get("exception", response_obj)
        error_str = str(exception)[:200] if exception else "unknown"
        logger.error(f"[LLM] FAIL: {model} after {duration:.2f}s - {error_str}")


_timing_callback = LLMTimingCallback()

if os.getenv("BRAINTRUST_API_KEY"):
    litellm.callbacks = ["braintrust", _timing_callback]
else:
    litellm.callbacks = [_timing_callback]


class LLMError(Exception):
    def __init__(self, message: str, error_type: str = "llm_error"):
        super().__init__(message)
        self.error_type = error_type


def setup_api_keys() -> None:
    if not config:
        return
    
    if getattr(config, 'ANTHROPIC_API_KEY', None):
        os.environ["ANTHROPIC_API_KEY"] = config.ANTHROPIC_API_KEY
    
    if getattr(config, 'OPENAI_API_KEY', None):
        os.environ["OPENAI_API_KEY"] = config.OPENAI_API_KEY
    
    if getattr(config, 'OPENROUTER_API_KEY', None):
        os.environ["OPENROUTER_API_KEY"] = config.OPENROUTER_API_KEY
        openrouter_base = getattr(config, 'OPENROUTER_API_BASE', None) or "https://openrouter.ai/api/v1"
        os.environ["OPENROUTER_API_BASE"] = openrouter_base
    
    if getattr(config, 'OR_APP_NAME', None):
        os.environ["OR_APP_NAME"] = config.OR_APP_NAME
    if getattr(config, 'OR_SITE_URL', None):
        os.environ["OR_SITE_URL"] = config.OR_SITE_URL
    
    if getattr(config, 'AWS_BEARER_TOKEN_BEDROCK', None):
        os.environ["AWS_BEARER_TOKEN_BEDROCK"] = config.AWS_BEARER_TOKEN_BEDROCK
    region = getattr(config, 'AWS_REGION_NAME', None)
    if region:
        os.environ["AWS_REGION_NAME"] = region
    elif not os.environ.get("AWS_REGION_NAME"):
        os.environ["AWS_REGION_NAME"] = "us-west-2"
    _register_bedrock_gpt_litellm_models()


def _register_bedrock_gpt_litellm_models() -> None:
    """Keep tools on Bedrock GPT requests.

    LiteLLM parses ``bedrock/converse/us.openai.*`` as provider ``bedrock`` plus
    model ``converse/us.openai.*``. That stripped ID is not in the cost map, so
    ``drop_params=True`` silently removes tools and the model just talks.
    """
    try:
        from core.ai_models.registry import BedrockConfig
    except Exception:
        return

    template = {
        "litellm_provider": "bedrock_converse",
        "mode": "chat",
        "supports_function_calling": True,
        "supports_tool_choice": True,
        "supports_vision": True,
        "supports_prompt_caching": False,
        "supports_reasoning": False,
    }
    for geo_key in (
        "gpt_5_5",
        "gpt_5_6_luna",
        "gpt_5_6_terra",
        "gpt_5_6_sol",
        "gpt_6_luna",
        "gpt_6_sol",
        "gpt_6_1_sol",
        "gpt_6_astra",
        "gpt_6_2_sol",
        "gpt_6_2_astra",
        "gpt_6_3_astra",
    ):
        geo_id = BedrockConfig.GEO_MODEL_IDS[geo_key]
        base_id = geo_id.split(".", 1)[-1] if geo_id.startswith(("us.", "global.")) else geo_id
        for model_id in (
            geo_id,
            base_id,
            f"bedrock/{geo_id}",
            f"bedrock/converse/{geo_id}",
            f"converse/{geo_id}",
        ):
            existing = litellm.model_cost.get(model_id) or {}
            litellm.model_cost[model_id] = {**existing, **template}


def _configure_openai_compatible(model_name: str, api_key: Optional[str], api_base: Optional[str]) -> None:
    if not model_name.startswith("openai-compatible/"):
        return
    
    key = api_key or getattr(config, 'OPENAI_COMPATIBLE_API_KEY', None)
    base = api_base or getattr(config, 'OPENAI_COMPATIBLE_API_BASE', None)
    
    if not key or not base:
        raise LLMError("OPENAI_COMPATIBLE_API_KEY and OPENAI_COMPATIBLE_API_BASE required for openai-compatible models")


def _save_debug_input(params: Dict[str, Any]) -> Optional[str]:
    """Save LLM input for debugging. Returns correlation_id for tracking."""
    return llm_debug.log_input(
        model=params.get("model", "unknown"),
        messages=params.get("messages", []),
        temperature=params.get("temperature"),
        max_tokens=params.get("max_tokens"),
        stop=params.get("stop"),
        stream=params.get("stream"),
        tools=params.get("tools"),
        tool_choice=params.get("tool_choice"),
        frequency_penalty=params.get("frequency_penalty"),
    )


_INTERNAL_MESSAGE_PROPERTIES = {
    "message_id",
    "_db_type",
    "_image_kind",
    "_image_omitted",
    "_is_summary_inline",
    "_already_archived",
    "_is_summary",
}


def _strip_internal_properties(messages: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
    cleaned_messages = []
    for msg in messages:
        if not isinstance(msg, dict):
            cleaned_messages.append(msg)
            continue
        
        cleaned_msg = {k: v for k, v in msg.items() if k not in _INTERNAL_MESSAGE_PROPERTIES}
        cleaned_messages.append(cleaned_msg)
    
    return cleaned_messages


# LiteLLM's token_counter charges ~85 tokens for an image block (it counts
# the URL/metadata text), while vision models charge by pixel dimensions —
# Claude/Bedrock use (width * height) / 750 after resizing to a 1568px long
# edge, i.e. roughly 1.5-2k tokens for a typical screenshot or render. Use a
# flat mid-range estimate so image-heavy threads don't undercount by ~90k
# tokens and slip past the compaction threshold.
IMAGE_TOKEN_ESTIMATE = 1_600

_IMAGE_BLOCK_TYPES = {"image_url", "image", "input_image", "image_file"}


def _count_image_blocks(value: Any) -> int:
    if isinstance(value, dict):
        if value.get("type") in _IMAGE_BLOCK_TYPES or "image_url" in value or set(value.keys()) == {"image"}:
            return 1
        return sum(_count_image_blocks(v) for v in value.values())
    if isinstance(value, list):
        return sum(_count_image_blocks(item) for item in value)
    return 0


async def estimate_llm_request_tokens(
    messages: List[Dict[str, Any]],
    model_name: str,
    tools: Optional[List[Dict[str, Any]]] = None,
    tool_choice: str = "auto",
) -> int:
    """Estimate token usage using the same payload shape as LLM calls.

    This mirrors make_llm_api_call preprocessing by stripping internal-only
    message fields before counting.
    """
    cleaned_messages = _strip_internal_properties(messages)
    count_kwargs: Dict[str, Any] = {
        "model": model_name,
        "messages": cleaned_messages,
    }
    if tools:
        count_kwargs["tools"] = tools
        count_kwargs["tool_choice"] = tool_choice

    text_tokens = await asyncio.to_thread(litellm.token_counter, **count_kwargs)
    return text_tokens + _count_image_blocks(cleaned_messages) * IMAGE_TOKEN_ESTIMATE


def _is_bedrock_model(model_str: str) -> bool:
    return "bedrock" in (model_str or "").lower()


def _is_gpt_bedrock_model(model_str: str) -> bool:
    lowered = (model_str or "").lower()
    return _is_bedrock_model(lowered) and ("openai.gpt" in lowered or "us.openai." in lowered)


def _strip_cache_control(value: Any) -> Any:
    if isinstance(value, dict):
        return {k: _strip_cache_control(v) for k, v in value.items() if k != "cache_control"}
    if isinstance(value, list):
        return [_strip_cache_control(item) for item in value]
    return value


def _should_fallback_from_bedrock(error: Exception) -> bool:
    from core.agentpress.error_processor import (
        BudgetExceededError,
        ContentPolicyViolationError,
        ContextWindowExceededError,
    )
    if isinstance(error, (ContextWindowExceededError, ContentPolicyViolationError, BudgetExceededError)):
        return False
    return True


def _sanitize_llm_params(params: Dict[str, Any], resolved_model_name: str) -> None:
    model_str = params.get("model", "") or ""
    lowered = model_str.lower()

    if "kimi" in lowered:
        params["frequency_penalty"] = 0

    # Bedrock Claude (Sonnet 5 / Opus 5 / Fable / Haiku) rejects temperature.
    if _is_bedrock_model(model_str) and (
        "anthropic" in lowered
        or "claude" in lowered
        or "fable" in lowered
        or "fable" in (resolved_model_name or "").lower()
    ):
        params.pop("temperature", None)
        params.pop("top_p", None)

    if _is_gpt_bedrock_model(model_str):
        params.pop("frequency_penalty", None)
        params.pop("reasoning_split", None)
        if params.get("temperature") in (0, 0.0):
            params.pop("temperature", None)
        # Bedrock GPT rejects Anthropic cache_control / cachePoint.
        if params.get("messages") is not None:
            params["messages"] = _strip_cache_control(params["messages"])
        if params.get("tools") is not None:
            params["tools"] = _strip_cache_control(params["tools"])
        # Default GPT-5.6 reasoning hides tokens from delta.content; keep effort low
        # and do not drop tools/reasoning for these unmapped converse IDs.
        params["reasoning"] = {"effort": "low"}
        params["drop_params"] = False


def _apply_openrouter_session_id(params: Dict[str, Any], session_id: Optional[str]) -> None:
    """Pin OpenRouter sticky routing to a conversation/thread for prompt-cache hits."""
    if not session_id:
        return
    model = str(params.get("model") or "")
    if not model.startswith("openrouter/"):
        return
    sid = str(session_id)[:256]
    extra_body = dict(params.get("extra_body") or {})
    extra_body.setdefault("session_id", sid)
    params["extra_body"] = extra_body
    extra_headers = dict(params.get("extra_headers") or {})
    extra_headers.setdefault("x-session-id", sid)
    params["extra_headers"] = extra_headers


def _params_for_openrouter_fallback(
    params: Dict[str, Any],
    fallback_id: str,
    session_id: Optional[str] = None,
) -> Dict[str, Any]:
    fallback_params = dict(params)
    fallback_params["model"] = fallback_id
    fallback_params.pop("aws_region_name", None)
    extra_body = dict(fallback_params.get("extra_body") or {})
    extra_body.setdefault("app", getattr(config, "OR_APP_NAME", None) or "Dobby.now")
    output_config = fallback_params.pop("output_config", None)
    if isinstance(output_config, dict) and output_config.get("effort"):
        extra_body["reasoning"] = {"effort": output_config["effort"]}
    fallback_params["extra_body"] = extra_body
    sticky_session = session_id or extra_body.get("session_id")
    _apply_openrouter_session_id(fallback_params, sticky_session)
    return fallback_params


async def _invoke_litellm(
    params: Dict[str, Any],
    model_name: str,
    stream: bool,
    call_start: float,
):
    import time as time_module

    correlation_id = _save_debug_input(params)

    if stream:
        response = await litellm.acompletion(**params)
        ttft = time_module.monotonic() - call_start

        if ttft > 30.0:
            logger.error(f"[LLM] TTFT={ttft:.2f}s (CRITICAL) {model_name}")
        elif ttft > 10.0:
            logger.warning(f"[LLM] TTFT={ttft:.2f}s (slow) {model_name}")
        else:
            logger.info(f"[LLM] TTFT={ttft:.2f}s {model_name}")

        if hasattr(response, '__aiter__'):
            return _wrap_streaming_response(
                response,
                call_start,
                model_name,
                ttft_seconds=ttft,
                correlation_id=correlation_id,
            )
        return response

    response = await litellm.acompletion(**params)
    duration = time_module.monotonic() - call_start
    logger.info(f"[LLM] {duration:.2f}s {model_name}")
    return response


# These Claude models think before they answer, and those thinking tokens count
# toward max_tokens. Agent calls omit max_tokens, so the request falls back to
# 4096 and the reply never starts. 128k is their output ceiling.
ADAPTIVE_THINKING_OUTPUT_TOKENS = 128_000


def default_output_token_limit(model_name: str) -> Optional[int]:
    """Output cap to send when the caller did not set one."""
    if _model_thinks_within_output_limit(model_name):
        return ADAPTIVE_THINKING_OUTPUT_TOKENS
    return None


def _model_thinks_within_output_limit(model_name: str) -> bool:
    from core.ai_models import model_manager

    names = [model_name or ""]
    resolved = model_manager.resolve_model_id(model_name) if model_name else None
    if resolved:
        names.append(resolved)
        model = model_manager.get(resolved)
        if model is not None:
            names.append(model.id)
            if model.litellm_model_id:
                names.append(model.litellm_model_id)
            names.extend(model.aliases or [])
    blob = " ".join(names).lower().replace("_", "-")
    return any(
        token in blob
        for token in (
            "sonnet-5.5",
            "sonnet-5-5",
            "opus-5",
            "fable-5",
            "haiku-5.5",
            "haiku-5-5",
        )
    )


async def make_llm_api_call(
    messages: List[Dict[str, Any]],
    model_name: str,
    response_format: Optional[Any] = None,
    temperature: float = 0,
    max_tokens: Optional[int] = None,
    tools: Optional[List[Dict[str, Any]]] = None,
    tool_choice: str = "auto",
    api_key: Optional[str] = None,
    api_base: Optional[str] = None,
    stream: bool = True,
    top_p: Optional[float] = None,
    model_id: Optional[str] = None,
    headers: Optional[Dict[str, str]] = None,
    extra_headers: Optional[Dict[str, str]] = None,
    stop: Optional[List[str]] = None,
    frequency_penalty: Optional[float] = 0.2,
    output_config: Optional[Dict[str, Any]] = None,
    session_id: Optional[str] = None,
) -> Union[Dict[str, Any], AsyncGenerator, ModelResponse]:
    messages = _strip_internal_properties(messages)
    
    if model_name == "mock-ai":
        logger.info(f"[LLM] Using mock provider for testing")
        from core.test_harness.mock_llm import get_mock_provider
        mock_provider = get_mock_provider(delay_ms=20)
        return mock_provider.acompletion(
            messages=messages,
            model=model_name,
            stream=stream,
            tools=tools,
            temperature=temperature,
            max_tokens=max_tokens
        )
    
    _configure_openai_compatible(model_name, api_key, api_base)
    
    from core.ai_models import model_manager
    resolved_model_name = model_manager.resolve_model_id(model_name) or model_name
    if max_tokens is None:
        max_tokens = default_output_token_limit(resolved_model_name)
    logger.info(f"[LLM] call: {model_name} ({len(messages)} msgs, max_tokens={max_tokens})")
    
    override_params = {
        "messages": messages,
        "temperature": temperature,
        "stream": stream,
    }
    
    if response_format is not None:
        override_params["response_format"] = response_format
    if top_p is not None:
        override_params["top_p"] = top_p
    if api_key is not None:
        override_params["api_key"] = api_key
    if api_base is not None:
        override_params["api_base"] = api_base
    if stop is not None:
        override_params["stop"] = stop
    if headers is not None:
        override_params["headers"] = headers
    if extra_headers is not None:
        override_params["extra_headers"] = extra_headers
    if frequency_penalty is not None:
        override_params["frequency_penalty"] = frequency_penalty
    if max_tokens is not None:
        override_params["max_tokens"] = max_tokens
    if output_config is not None:
        override_params["output_config"] = output_config

    params = model_manager.get_litellm_params(resolved_model_name, **override_params)
    if output_config is not None and str(params.get("model") or "").startswith("openrouter/"):
        extra_body = dict(params.get("extra_body") or {})
        if output_config.get("effort"):
            extra_body["reasoning"] = {"effort": output_config["effort"]}
        params["extra_body"] = extra_body
        params.pop("output_config", None)

    if tools:
        params["tools"] = tools
        params["tool_choice"] = tool_choice
    
    if model_id:
        params["model_id"] = model_id
    if stream:
        params["stream_options"] = {"include_usage": True}

    _apply_openrouter_session_id(params, session_id)

    _sanitize_llm_params(params, resolved_model_name)

    resolved_model = model_manager.get(resolved_model_name)
    fallback_id = getattr(resolved_model, "fallback_litellm_model_id", None) if resolved_model else None
    
    import time as time_module
    call_start = time_module.monotonic()
    
    try:
        return await _invoke_litellm(params, model_name, stream, call_start)
    except Exception as e:
        total_time = time_module.monotonic() - call_start
        if (
            fallback_id
            and _is_bedrock_model(params.get("model", ""))
            and _should_fallback_from_bedrock(e)
        ):
            logger.warning(
                f"[LLM] Bedrock failed for {params.get('model')} after {total_time:.2f}s; "
                f"retrying OpenRouter {fallback_id}: {str(e)[:200]}"
            )
            fallback_params = _params_for_openrouter_fallback(
                params, fallback_id, session_id=session_id
            )
            _sanitize_llm_params(fallback_params, fallback_id)
            fallback_start = time_module.monotonic()
            try:
                return await _invoke_litellm(fallback_params, model_name, stream, fallback_start)
            except Exception as fallback_error:
                fallback_time = time_module.monotonic() - fallback_start
                logger.error(
                    f"[LLM] OpenRouter fallback error after {fallback_time:.2f}s "
                    f"for {model_name}: {str(fallback_error)[:100]}"
                )
                processed_error = ErrorProcessor.process_llm_error(
                    fallback_error, context={"model": model_name, "fallback": fallback_id}
                )
                ErrorProcessor.log_error(processed_error)
                raise LLMError(processed_error.message, error_type=processed_error.error_type)

        logger.error(f"[LLM] call error after {total_time:.2f}s for {model_name}: {str(e)[:100]}")
        processed_error = ErrorProcessor.process_llm_error(e, context={"model": model_name})
        ErrorProcessor.log_error(processed_error)
        raise LLMError(processed_error.message, error_type=processed_error.error_type)


async def _wrap_streaming_response(response, start_time: float, model_name: str, ttft_seconds: float = None, correlation_id: str = None) -> AsyncGenerator:
    import time as time_module
    chunk_count = 0
    last_chunk_time = time_module.monotonic()
    
    # Debug output collection
    debug_chunks = [] if (config and getattr(config, 'DEBUG_SAVE_LLM_IO', False)) else None
    accumulated_content = ""
    accumulated_tool_calls = []
    finish_reason = None
    
    try:
        if ttft_seconds is not None:
            yield {"__llm_ttft_seconds__": ttft_seconds, "model": model_name}
        
        async for chunk in response:
            chunk_count += 1
            current_time = time_module.monotonic()
            gap_ms = (current_time - last_chunk_time) * 1000
            
            if gap_ms > 500 and chunk_count > 1:
                logger.warning(f"[LLM] ⚠️ Chunk #{chunk_count} gap: {gap_ms:.0f}ms (model={model_name})")
            
            last_chunk_time = current_time
            
            # Capture debug info
            if debug_chunks is not None:
                try:
                    if hasattr(chunk, 'choices') and chunk.choices:
                        choice = chunk.choices[0]
                        delta = getattr(choice, 'delta', None)
                        if delta:
                            if hasattr(delta, 'content') and delta.content:
                                accumulated_content += delta.content
                            if hasattr(delta, 'tool_calls') and delta.tool_calls:
                                for tc in delta.tool_calls:
                                    tc_dict = {
                                        "index": getattr(tc, 'index', 0),
                                        "id": getattr(tc, 'id', None),
                                        "type": getattr(tc, 'type', None),
                                    }
                                    if hasattr(tc, 'function') and tc.function:
                                        tc_dict["function"] = {
                                            "name": getattr(tc.function, 'name', None),
                                            "arguments": getattr(tc.function, 'arguments', None),
                                        }
                                    debug_chunks.append({"chunk": chunk_count, "tool_call_delta": tc_dict})
                        fr = getattr(choice, 'finish_reason', None)
                        if fr:
                            finish_reason = fr
                except Exception:
                    pass
            
            yield chunk
    except Exception as e:
        processed_error = ErrorProcessor.process_llm_error(e)
        ErrorProcessor.log_error(processed_error)
        raise LLMError(processed_error.message)
    finally:
        duration = time_module.monotonic() - start_time if start_time else 0.0
        if duration > 0:
            logger.info(f"[LLM] {duration:.2f}s total, {chunk_count} chunks - {model_name}")
        
        # Save debug output with correlation_id
        if debug_chunks is not None:
            _save_debug_output(model_name, accumulated_content, accumulated_tool_calls, debug_chunks, finish_reason, chunk_count, duration, correlation_id)


def _save_debug_output(
    model_name: str, 
    content: str, 
    tool_calls: list, 
    chunks: list, 
    finish_reason: str, 
    chunk_count: int, 
    duration: float,
    correlation_id: Optional[str] = None
) -> None:
    """Save LLM output stream for debugging."""
    llm_debug.log_output(
        model=model_name,
        content=content,
        tool_calls=tool_calls if tool_calls else None,
        finish_reason=finish_reason,
        chunk_count=chunk_count,
        duration_seconds=duration,
        correlation_id=correlation_id,
        tool_call_deltas_sample=chunks[-50:] if len(chunks) > 50 else chunks,
        total_tool_call_deltas=len(chunks),
    )


setup_api_keys()
logger.info(f"[LLM] Module initialized: retries={litellm.num_retries}, timeout={litellm.request_timeout}s, stream_timeout={litellm.stream_timeout}s")


_prewarm_cache: Dict[str, float] = {}
_PREWARM_CACHE_TTL = 60.0


async def prewarm_llm_connection(model_name: str) -> None:
    import time as time_module
    
    cache_key = model_name
    now = time_module.monotonic()
    if cache_key in _prewarm_cache:
        if now - _prewarm_cache[cache_key] < _PREWARM_CACHE_TTL:
            logger.debug(f"[LLM] Connection already warm for {model_name}")
            return
    
    try:
        from core.ai_models import model_manager
        resolved_model_name = model_manager.resolve_model_id(model_name) or model_name
        
        start = time_module.monotonic()
        
        params = model_manager.get_litellm_params(
            resolved_model_name,
            messages=[{"role": "user", "content": "hi"}],
            temperature=0,
            max_tokens=1,
            stream=False,
        )
        
        try:
            await asyncio.wait_for(
                litellm.acompletion(**params),
                timeout=5.0
            )
        except asyncio.TimeoutError:
            pass
        except Exception:
            pass
        
        elapsed = (time_module.monotonic() - start) * 1000
        _prewarm_cache[cache_key] = now
        logger.info(f"[LLM] Connection pre-warmed for {model_name} in {elapsed:.0f}ms")
        
    except Exception as e:
        logger.debug(f"[LLM] Connection pre-warm failed for {model_name}: {e}")


async def prewarm_llm_connection_background(model_name: str) -> None:
    asyncio.create_task(_safe_prewarm(model_name))


async def _safe_prewarm(model_name: str) -> None:
    try:
        await prewarm_llm_connection(model_name)
    except Exception as e:
        logger.debug(f"[LLM] Background prewarm error: {e}")


if __name__ == "__main__":
    from litellm import completion

    setup_api_keys()

    response = completion(
        model="bedrock/anthropic.claude-sonnet-4-20250115-v1:0",
        messages=[{"role": "user", "content": "Hello! Testing 1M context window."}],
        max_tokens=100,
        extra_headers={
            "anthropic-beta": "context-1m-2025-08-07"
        }
    )
