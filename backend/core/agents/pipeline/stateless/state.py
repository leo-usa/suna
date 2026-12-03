import asyncio
import json
import time
import uuid
from collections import deque, OrderedDict
from dataclasses import dataclass, field
from decimal import Decimal
from typing import Dict, Any, List, Optional, Deque, ClassVar, Tuple, TYPE_CHECKING

from core.utils.logger import logger
from core.agents.pipeline.stateless.config import config as stateless_config

if TYPE_CHECKING:
    from core.agents.pipeline.context import PipelineContext


# Keep only the latest N workspace load_image payloads with pixels; older ones
# become text stubs so visual QA loops do not re-bill every prior frame.
MAX_LOADED_IMAGES_IN_CONTEXT = 3

_LOADED_IMAGE_PREFIX = "[Image loaded from '"
_OMITTED_IMAGE_TEMPLATE = (
    "[Prior image from '{path}' omitted to save tokens. "
    "Re-load with load_image if you still need the pixels.]"
)


def _is_computer_screen_observation(msg: Dict[str, Any]) -> bool:
    content = msg.get("content")
    if not isinstance(content, list):
        return False
    has_image = False
    is_computer_screen = False
    for part in content:
        if not isinstance(part, dict):
            continue
        if part.get("type") == "image_url":
            has_image = True
        if part.get("type") == "text":
            text = str(part.get("text") or "")
            if (
                text.startswith("Current screen")
                or text.startswith("Current Mac screen")
                or text.startswith("Actions so far")
                or text.strip() == "[Screenshot of this computer]"
            ):
                is_computer_screen = True
    return has_image and is_computer_screen


def _extract_loaded_image_path(msg: Dict[str, Any]) -> Optional[str]:
    content = msg.get("content")
    if not isinstance(content, list):
        return None
    for part in content:
        if not isinstance(part, dict) or part.get("type") != "text":
            continue
        text = str(part.get("text") or "")
        if text.startswith(_LOADED_IMAGE_PREFIX) and "']" in text:
            return text[len(_LOADED_IMAGE_PREFIX) : text.find("']", len(_LOADED_IMAGE_PREFIX))]
        if text.startswith("[Prior image from '") and "omitted to save tokens" in text:
            start = len("[Prior image from '")
            end = text.find("'", start)
            if end > start:
                return text[start:end]
    return None


def _is_active_loaded_image(msg: Dict[str, Any]) -> bool:
    """True when the message still carries image pixels from load_image."""
    if msg.get("_image_kind") == "computer_screenshot" or _is_computer_screen_observation(msg):
        return False
    if msg.get("_image_omitted"):
        return False
    content = msg.get("content")
    if not isinstance(content, list):
        return False
    has_image = False
    has_loaded_text = False
    for part in content:
        if not isinstance(part, dict):
            continue
        if part.get("type") == "image_url" and (part.get("image_url") or {}).get("url"):
            has_image = True
        if part.get("type") == "text" and str(part.get("text") or "").startswith(_LOADED_IMAGE_PREFIX):
            has_loaded_text = True
    return has_image and has_loaded_text


def _omit_loaded_image_message(msg: Dict[str, Any]) -> Dict[str, Any]:
    path = _extract_loaded_image_path(msg) or "unknown"
    omitted = dict(msg)
    omitted["content"] = [
        {"type": "text", "text": _OMITTED_IMAGE_TEMPLATE.format(path=path)}
    ]
    omitted["_image_omitted"] = True
    omitted["_image_kind"] = "loaded_image"
    return omitted


def _sanitize_tool_call_arguments(tool_call: Dict[str, Any]) -> Dict[str, Any]:
    func = tool_call.get("function") or {}
    args = func.get("arguments")
    if not isinstance(args, str):
        return tool_call
    try:
        json.loads(args)
        return tool_call
    except (json.JSONDecodeError, ValueError):
        # Providers reject the whole request when a replayed tool call carries
        # unparseable arguments, so persist a valid placeholder instead.
        logger.warning(
            f"Tool call {tool_call.get('id')} for '{func.get('name')}' had invalid JSON arguments: {args[:200]}"
        )
        sanitized = dict(tool_call)
        sanitized["function"] = {**func, "arguments": "{}"}
        return sanitized


@dataclass
class ToolResult:
    tool_call_id: str
    tool_name: str
    success: bool
    output: Any
    error: Optional[str] = None
    execution_time_ms: float = 0

@dataclass
class PendingWrite:
    write_type: str
    data: Dict[str, Any]
    created_at: float = field(default_factory=time.time)

class RunState:
    MAX_TOOL_RESULTS: ClassVar[int] = stateless_config.MAX_TOOL_RESULTS
    MAX_PENDING_WRITES: ClassVar[int] = stateless_config.MAX_PENDING_WRITES
    MAX_DURATION_SECONDS: ClassVar[int] = stateless_config.MAX_DURATION_SECONDS
    MAX_STEPS: ClassVar[int] = stateless_config.MAX_STEPS
    MAX_CONTENT_LENGTH: ClassVar[int] = stateless_config.MAX_CONTENT_LENGTH

    def __init__(
        self,
        run_id: str,
        thread_id: str,
        project_id: str,
        account_id: str,
        model_name: str = "",
        stream_key: str = "",
        agent_config: Optional[Dict[str, Any]] = None,
    ):
        self.run_id = run_id
        self.thread_id = thread_id
        self.project_id = project_id
        self.account_id = account_id
        self.model_name = model_name
        self.stream_key = stream_key or f"agent_run:{run_id}:stream"
        self.agent_config = agent_config

        self.agent_id: Optional[str] = None
        self.agent_version_id: Optional[str] = None
        self.system_prompt: Optional[Dict[str, Any]] = None
        self.tool_schemas: Optional[List[Dict[str, Any]]] = None

        # Actual prompt_tokens reported by the provider for the most recent
        # LLM call. The local token estimator can undercount (tokenizer and
        # runtime-message differences), so compaction also triggers off this.
        self.last_actual_prompt_tokens: int = 0
        self._last_actual_seeded: bool = False

        self._messages: Deque[Dict[str, Any]] = deque()
        self._tool_results: OrderedDict[str, ToolResult] = OrderedDict()
        self._pending_tool_calls: List[Dict[str, Any]] = []
        self._accumulated_content: str = ""
        self._accumulated_reasoning: str = ""
        self._deferred_tool_results: List[Tuple[ToolResult, Optional[str]]] = []

        self._step_counter: int = 0
        self._message_counter: int = 0

        self._start_time: float = time.time()
        self._last_activity: float = time.time()

        self._pending_writes: List[PendingWrite] = []
        self._flush_lock: asyncio.Lock = asyncio.Lock()
        self._flush_tasks: set = set()

        self._cancelled: bool = False
        self._terminated: bool = False
        self._termination_reason: Optional[str] = None

        if agent_config:
            self.agent_id = agent_config.get('agent_id')
            self.agent_version_id = agent_config.get('current_version_id')

    @classmethod
    async def create(cls, ctx: 'PipelineContext') -> 'RunState':
        state = cls(
            run_id=ctx.agent_run_id,
            thread_id=ctx.thread_id,
            project_id=ctx.project_id,
            account_id=ctx.account_id,
            model_name=ctx.model_name,
            stream_key=ctx.stream_key,
            agent_config=ctx.agent_config,
        )
        await state._load_initial_state()
        return state

    async def _load_initial_state(self) -> None:
        results = await asyncio.gather(
            self._load_messages(),
            self._check_credits(),
            return_exceptions=True,
        )
        # If message loading raised an exception, retry once
        if isinstance(results[0], Exception):
            logger.warning(f"[RunState] Message load failed ({results[0]}), retrying from DB...")
            try:
                await self._load_messages_from_db()
            except Exception as e:
                logger.error(f"[RunState] Message load retry failed: {e}")
        # Also retry if loaded 0 messages (possible DB/cache race)
        elif len(self._messages) == 0:
            logger.warning(f"[RunState] Message load returned 0 messages, retrying from DB...")
            try:
                await self._load_messages_from_db()
            except Exception as e:
                logger.error(f"[RunState] Message load retry failed: {e}")

        # Drop excess workspace image pixels from prior load_image calls so a
        # resumed visual-QA thread does not re-bill every historical frame.
        self.prune_loaded_images(keep_latest=MAX_LOADED_IMAGES_IN_CONTEXT)

        logger.info(f"[RunState] {self.run_id}: {len(self._messages)} msgs loaded")

    async def _load_messages(self) -> None:
        from core.cache.runtime_cache import get_cached_message_history
        from core.agentpress.thread_manager.services.messages.fetcher import MessageFetcher

        cached = await get_cached_message_history(self.thread_id)
        if cached:
            for msg in cached:
                self._messages.append(msg)
            return

        fetcher = MessageFetcher()
        messages = await fetcher.get_llm_messages(self.thread_id, lightweight=False)
        for msg in messages:
            self._messages.append(msg)

    async def _load_messages_from_db(self) -> None:
        """Fallback: load directly from DB, bypassing cache."""
        from core.agentpress.thread_manager.services.messages.fetcher import MessageFetcher

        fetcher = MessageFetcher()
        messages = await fetcher.get_llm_messages(self.thread_id, lightweight=False)
        for msg in messages:
            self._messages.append(msg)

    async def _check_credits(self) -> None:
        await self.ensure_credits(wait_for_cache_ms=3000)

    async def ensure_credits(self, wait_for_cache_ms: int = 0) -> bool:
        try:
            from core.billing.credits.integration import billing_integration
            from core.utils.config import config, EnvMode
            from core.agents.pipeline.ux_streaming import stream_user_error
            
            if config.ENV_MODE == EnvMode.LOCAL:
                logger.debug("[RunState] Skipping credit check in local mode")
                return True
            
            can_run, message, _ = await billing_integration.check_and_reserve_credits(
                self.account_id, wait_for_cache_ms=wait_for_cache_ms
            )
            
            if not can_run:
                logger.error(f"[RunState] {message}")
                self._terminate("insufficient_credits")
                await stream_user_error(
                    stream_key=self.stream_key,
                    error=message,
                    error_code="INSUFFICIENT_CREDITS"
                )
                return False
            return True
        except Exception as e:
            logger.warning(f"[RunState] Credit check failed: {e}")
            return True

    @property
    def step(self) -> int:
        return self._step_counter

    @property
    def is_active(self) -> bool:
        return not self._cancelled and not self._terminated

    @property
    def termination_reason(self) -> Optional[str]:
        return self._termination_reason

    # NOTE: credits_remaining removed - no longer tracking shadow balance

    @property
    def total_deducted(self) -> Decimal:
        return self._total_deducted

    @property
    def duration_seconds(self) -> float:
        return time.time() - self._start_time

    @property
    def pending_write_count(self) -> int:
        return len(self._pending_writes)

    def get_messages(self) -> List[Dict[str, Any]]:
        return list(self._messages)

    def should_continue(self) -> bool:
        if self._cancelled or self._terminated:
            return False

        if self.duration_seconds > self.MAX_DURATION_SECONDS:
            self._terminate("max_duration_exceeded")
            return False

        if self._step_counter >= self.MAX_STEPS:
            self._terminate("max_steps_exceeded")
            return False

        return True

    def next_step(self) -> int:
        self._step_counter += 1
        self._last_activity = time.time()
        return self._step_counter

    def cancel(self) -> None:
        self._cancelled = True

    def complete(self) -> None:
        self._terminated = True
        self._termination_reason = "completed"

    def _terminate(self, reason: str) -> None:
        self._terminated = True
        self._termination_reason = reason

    def append_content(self, content: str) -> None:
        if len(self._accumulated_content) + len(content) > self.MAX_CONTENT_LENGTH:
            logger.warning(f"[RunState] Content length limit reached ({self.MAX_CONTENT_LENGTH}), truncating")
            remaining = self.MAX_CONTENT_LENGTH - len(self._accumulated_content)
            if remaining > 0:
                self._accumulated_content += content[:remaining]
        else:
            self._accumulated_content += content
        self._last_activity = time.time()

    def append_reasoning(self, reasoning: str) -> None:
        if len(self._accumulated_reasoning) + len(reasoning) > self.MAX_CONTENT_LENGTH:
            logger.warning(f"[RunState] Reasoning length limit reached ({self.MAX_CONTENT_LENGTH}), truncating")
            remaining = self.MAX_CONTENT_LENGTH - len(self._accumulated_reasoning)
            if remaining > 0:
                self._accumulated_reasoning += reasoning[:remaining]
        else:
            self._accumulated_reasoning += reasoning
        self._last_activity = time.time()

    def drop_computer_screen_observations(self) -> None:
        kept: Deque[Dict[str, Any]] = deque()
        for msg in self._messages:
            if _is_computer_screen_observation(msg):
                continue
            kept.append(msg)
        self._messages = kept

    def loaded_image_ids_beyond_keep(
        self, keep_latest: int = MAX_LOADED_IMAGES_IN_CONTEXT
    ) -> List[str]:
        """Overflow load_image message_ids, oldest first — does not mutate state.

        Use this mid-run when a new image arrives: mutating already-sent image
        messages rewrites the Anthropic prompt-cache prefix and forces a full
        cache rewrite on the next step.
        """
        if keep_latest < 0:
            keep_latest = 0

        active = [
            msg for msg in self._messages if _is_active_loaded_image(msg)
        ]
        if len(active) <= keep_latest:
            return []

        overflow = active[: len(active) - keep_latest]
        return [
            str(msg.get("message_id"))
            for msg in overflow
            if msg.get("message_id")
        ]

    def prune_loaded_images(self, keep_latest: int = MAX_LOADED_IMAGES_IN_CONTEXT) -> List[str]:
        """Strip pixels from older load_image messages; keep the newest ``keep_latest``.

        Returns message_ids that were converted to text stubs (for DB omit).
        Prefer ``loaded_image_ids_beyond_keep`` mid-run so in-memory history
        (and prompt cache) stay stable until the next thread load.
        """
        if keep_latest < 0:
            keep_latest = 0

        active_indices = [
            i for i, msg in enumerate(self._messages) if _is_active_loaded_image(msg)
        ]
        if len(active_indices) <= keep_latest:
            return []

        to_omit = set(active_indices[: len(active_indices) - keep_latest])
        pruned_ids: List[str] = []
        kept: Deque[Dict[str, Any]] = deque()
        for i, msg in enumerate(self._messages):
            if i in to_omit:
                omitted = _omit_loaded_image_message(msg)
                mid = omitted.get("message_id")
                if mid:
                    pruned_ids.append(str(mid))
                kept.append(omitted)
            else:
                kept.append(msg)
        self._messages = kept
        if pruned_ids:
            logger.info(
                f"[RunState] Pruned {len(pruned_ids)} loaded image(s); "
                f"keeping latest {keep_latest} with pixels"
            )
        return pruned_ids

    def add_message(
        self,
        msg: Dict[str, Any],
        metadata: Optional[Dict[str, Any]] = None,
        persist_content: Optional[Dict[str, Any]] = None,
        persist: bool = True,
    ) -> str:
        self._message_counter += 1
        message_id = str(uuid.uuid4())

        msg_with_id = msg.copy()
        msg_with_id["message_id"] = message_id

        self._messages.append(msg_with_id)

        self._last_activity = time.time()

        if not persist:
            self._check_flush_threshold()
            return message_id

        # persist_content lets a caller keep a heavy payload (an inlined image) in memory
        # for the model while storing a compact equivalent in the thread history.
        self._pending_writes.append(PendingWrite(
            write_type="message",
            data={
                "message_id": message_id,
                "thread_id": self.thread_id,
                "type": msg.get("_db_type") or msg.get("role", "assistant"),
                "content": persist_content or msg,
                "metadata": metadata or {},
                "is_llm_message": True,
                "agent_id": self.agent_id,
                "agent_version_id": self.agent_version_id,
            }
        ))

        self._check_flush_threshold()
        return message_id

    def reserve_assistant_message_id(self) -> str:
        return str(uuid.uuid4())
    
    def finalize_assistant_message(
        self,
        tool_calls: Optional[List[Dict[str, Any]]] = None,
        thread_run_id: Optional[str] = None,
        message_id: Optional[str] = None
    ) -> str:
        msg = {"role": "assistant", "content": self._accumulated_content or None}
        if tool_calls:
            tool_calls = [_sanitize_tool_call_arguments(tc) for tc in tool_calls]
            msg["tool_calls"] = tool_calls

        metadata = {}
        if thread_run_id:
            metadata["thread_run_id"] = thread_run_id
        if self._accumulated_reasoning:
            metadata["reasoning_content"] = self._accumulated_reasoning
        if tool_calls:
            unified_tool_calls = []
            for tc in tool_calls:
                args_str = tc.get("function", {}).get("arguments", "{}")
                try:
                    args_parsed = json.loads(args_str) if isinstance(args_str, str) else args_str
                except (json.JSONDecodeError, TypeError):
                    args_parsed = args_str

                unified_tc = {
                    "tool_call_id": tc.get("id"),
                    "function_name": tc.get("function", {}).get("name"),
                    "arguments": args_parsed,
                    "source": "native"
                }
                unified_tool_calls.append(unified_tc)
            metadata["tool_calls"] = unified_tool_calls

        actual_message_id = message_id if message_id else str(uuid.uuid4())

        msg_with_id = msg.copy()
        msg_with_id["message_id"] = actual_message_id
        # Include reasoning_content in the message for models that require it
        # (e.g., Kimi K2.5 with thinking mode enabled)
        if self._accumulated_reasoning and tool_calls:
            msg_with_id["reasoning_content"] = self._accumulated_reasoning

        self._messages.append(msg_with_id)

        self._last_activity = time.time()

        self._pending_writes.append(PendingWrite(
            write_type="message",
            data={
                "message_id": actual_message_id,
                "thread_id": self.thread_id,
                "type": msg.get("role", "assistant"),
                "content": msg,
                "metadata": metadata or {},
                "is_llm_message": True,
                "agent_id": self.agent_id,
                "agent_version_id": self.agent_version_id,
            }
        ))

        self._check_flush_threshold()
        self._accumulated_content = ""
        self._accumulated_reasoning = ""
        return actual_message_id

    def queue_tool_call(self, tool_call: Dict[str, Any]) -> None:
        self._pending_tool_calls.append(tool_call)
        self._last_activity = time.time()

    def has_pending_tools(self) -> bool:
        return len(self._pending_tool_calls) > 0

    def take_pending_tools(self) -> List[Dict[str, Any]]:
        tools = self._pending_tool_calls.copy()
        self._pending_tool_calls.clear()
        return tools

    def add_status_message(self, content: Dict[str, Any], metadata: Optional[Dict[str, Any]] = None) -> str:
        self._message_counter += 1
        message_id = str(uuid.uuid4())
        
        self._last_activity = time.time()

        self._pending_writes.append(PendingWrite(
            write_type="message",
            data={
                "message_id": message_id,
                "thread_id": self.thread_id,
                "type": "status",
                "content": content,
                "metadata": metadata or {},
                "is_llm_message": False,
                "agent_id": None,
                "agent_version_id": None,
            }
        ))

        self._check_flush_threshold()
        return message_id

    def add_llm_response_start(self, llm_response_id: str, auto_continue_count: int, model: str, thread_run_id: str) -> str:
        self._message_counter += 1
        message_id = str(uuid.uuid4())
        
        content = {
            "llm_response_id": llm_response_id,
            "auto_continue_count": auto_continue_count,
            "model": model,
            "timestamp": time.strftime("%Y-%m-%dT%H:%M:%S.000000+00:00", time.gmtime())
        }
        
        metadata = {
            "thread_run_id": thread_run_id,
            "llm_response_id": llm_response_id
        }
        
        self._last_activity = time.time()

        self._pending_writes.append(PendingWrite(
            write_type="message",
            data={
                "message_id": message_id,
                "thread_id": self.thread_id,
                "type": "llm_response_start",
                "content": content,
                "metadata": metadata,
                "is_llm_message": False,
                "agent_id": None,
                "agent_version_id": None,
            }
        ))

        self._check_flush_threshold()
        return message_id

    def add_llm_response_end(self, llm_response_id: str, thread_run_id: str, response_data: Optional[Dict[str, Any]] = None) -> str:
        self._message_counter += 1
        message_id = str(uuid.uuid4())
        
        content = response_data or {}
        content["llm_response_id"] = llm_response_id
        
        metadata = {
            "thread_run_id": thread_run_id,
            "llm_response_id": llm_response_id
        }
        
        self._last_activity = time.time()

        self._pending_writes.append(PendingWrite(
            write_type="message",
            data={
                "message_id": message_id,
                "thread_id": self.thread_id,
                "type": "llm_response_end",
                "content": content,
                "metadata": metadata,
                "is_llm_message": False,
                "agent_id": None,
                "agent_version_id": None,
            }
        ))

        self._check_flush_threshold()
        return message_id

    def record_tool_result(self, result: ToolResult, assistant_message_id: Optional[str] = None, defer_message: bool = False) -> None:
        while len(self._tool_results) >= self.MAX_TOOL_RESULTS:
            self._tool_results.popitem(last=False)

        self._tool_results[result.tool_call_id] = result
        self._last_activity = time.time()

        if defer_message:
            self._deferred_tool_results.append((result, assistant_message_id))
            return

        self._add_tool_result_message(result, assistant_message_id)

    def _add_tool_result_message(self, result: ToolResult, assistant_message_id: Optional[str] = None) -> str:
        output_for_metadata = result.output
        if isinstance(result.output, str):
            content_value = result.output
            try:
                parsed = json.loads(result.output)
                if isinstance(parsed, (dict, list)):
                    output_for_metadata = parsed
            except (json.JSONDecodeError, TypeError):
                pass
        elif result.output is None:
            content_value = ""
            output_for_metadata = None
        else:
            try:
                content_value = json.dumps(result.output)
            except (TypeError, ValueError):
                content_value = str(result.output)

        structured_result = {
            "success": result.success,
            "output": output_for_metadata,
            "error": result.error
        }

        metadata = {
            "tool_call_id": result.tool_call_id,
            "function_name": result.tool_name,
            "result": structured_result,
            "return_format": "native"
        }
        if assistant_message_id:
            metadata["assistant_message_id"] = assistant_message_id

        return self.add_message({
            "role": "tool",
            "tool_call_id": result.tool_call_id,
            "name": result.tool_name,
            "content": content_value,
        }, metadata)

    def commit_deferred_tool_results(self) -> int:
        count = 0
        for result, assistant_message_id in self._deferred_tool_results:
            self._add_tool_result_message(result, assistant_message_id)
            count += 1
        
        self._deferred_tool_results.clear()
        return count

    def trigger_flush(self) -> None:
        if self._pending_writes:
            task = asyncio.create_task(self.flush())
            self._flush_tasks.add(task)
            task.add_done_callback(lambda t: self._flush_tasks.discard(t))

    def get_tool_result(self, tool_call_id: str) -> Optional[ToolResult]:
        return self._tool_results.get(tool_call_id)

    def has_credits(self, required: Decimal = Decimal("0.001")) -> bool:
        return self._credit_shadow >= required

    def _check_flush_threshold(self) -> None:
        if len(self._pending_writes) >= self.MAX_PENDING_WRITES:
            task = asyncio.create_task(self.flush())
            self._flush_tasks.add(task)
            task.add_done_callback(lambda t: self._flush_tasks.discard(t))

            from core.agents.pipeline.stateless.metrics import metrics
            metrics.flush_tasks_active.set(len(self._flush_tasks))

    async def flush(self) -> int:
        from core.agents.pipeline.stateless.persistence.wal import wal, WriteType
        from core.agents.pipeline.stateless.persistence.batch import batch_writer

        async with self._flush_lock:
            if not self._pending_writes:
                return 0

            writes = self._pending_writes.copy()
            self._pending_writes.clear()

            start_time = time.time()

            try:
                for w in writes:
                    write_type = WriteType.MESSAGE if w.write_type == "message" else WriteType.CREDIT
                    await wal.append(self.run_id, write_type, w.data)

                result = await batch_writer.flush_run(self.run_id, self.account_id)

                from core.agents.pipeline.stateless.metrics import metrics
                metrics.record_writes_flushed(result.success_count, result.duration_ms / 1000)

                if result.dlq_count > 0:
                    metrics.writes_dropped.inc(result.dlq_count)

                return result.success_count

            except Exception as e:
                logger.error(f"[RunState] Flush failed: {e}")
                for w in writes:
                    write_type = WriteType.MESSAGE if w.write_type == "message" else WriteType.CREDIT
                    try:
                        await wal.append(self.run_id, write_type, w.data)
                    except Exception as wal_error:
                        logger.error(f"[RunState] WAL append failed: {wal_error}")
                return 0

    async def cleanup(self) -> None:
        from core.agents.pipeline.stateless.persistence.wal import wal

        if self._flush_tasks:
            for task in list(self._flush_tasks):
                if not task.done():
                    task.cancel()
            self._flush_tasks.clear()

        try:
            await self.flush()
        except Exception as e:
            logger.warning(f"[RunState] Final flush in cleanup failed: {e}")

        try:
            await wal.cleanup_run(self.run_id)
        except Exception as e:
            logger.warning(f"[RunState] WAL cleanup failed: {e}")

        self._messages.clear()
        self._tool_results.clear()
        self._pending_tool_calls.clear()
        self._pending_writes.clear()
        self._deferred_tool_results.clear()

        self._accumulated_content = ""
        self._accumulated_reasoning = ""
        self.system_prompt = None
        self.tool_schemas = None
        self.agent_config = None

    def to_dict(self) -> Dict[str, Any]:
        return {
            "run_id": self.run_id,
            "thread_id": self.thread_id,
            "step": self._step_counter,
            "messages": len(self._messages),
            "pending_writes": len(self._pending_writes),
            "duration": self.duration_seconds,
            "active": self.is_active,
        }
