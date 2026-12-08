"""Small async model manager over official LangChain adapters; no product routes."""
import asyncio
import logging
from contextlib import AsyncExitStack, aclosing, asynccontextmanager
from dataclasses import dataclass
from typing import Literal
from uuid import uuid4
from urllib.parse import urlsplit

import anthropic
import httpx
import httpx2
import openai
from langchain_anthropic import ChatAnthropic
from langchain_core.exceptions import OutputParserException
from langchain_core.messages import AIMessage, BaseMessage
from langchain_core.runnables import RunnableSequence
from langchain_openai import ChatOpenAI
from langsmith import tracing_context
from pydantic import BaseModel, ConfigDict, Field, ValidationError, field_validator

from config.llm_conf import CallPolicy, ModelConfig, ModelConfigError, ModelSettings, get_api_key

logger = logging.getLogger(__name__)


class LLMError(RuntimeError):
    def __init__(self, code: str, request_id: str):
        self.code = code
        self.request_id = request_id
        super().__init__(f'Model request failed ({code}); request_id={request_id}')


class Message(BaseModel):
    model_config = ConfigDict(extra='forbid', strict=True, frozen=True)
    role: Literal['system', 'user', 'assistant']
    content: str = Field(min_length=1, max_length=1000000)

    @field_validator('content')
    @classmethod
    def nonblank(cls, value):
        if not value.strip():
            raise ValueError('blank message')
        return value


@dataclass(frozen=True)
class Generation:
    model_id: str
    request_id: str
    text: str
    usage: dict | None
    usage_source: Literal['actual', 'unknown']
    structured: BaseModel | None = None
    tool_calls: tuple[dict, ...] = ()


@dataclass(frozen=True)
class StreamDelta:
    model_id: str
    request_id: str
    text: str = ''
    done: bool = False
    usage: dict | None = None
    usage_source: Literal['actual', 'unknown'] = 'unknown'
    finish_reason: Literal['stop', 'unknown'] = 'unknown'


@asynccontextmanager
async def official_model(config: ModelConfig, policy: CallPolicy):
    key = get_api_key(config)
    # Own both clients explicitly; official adapters handle protocols and SSE.
    http = httpx if config.protocol == 'openai' else httpx2
    def connection_budget(request):
        # SDK timeout arguments may override client defaults; enforce connect separately.
        request.extensions.setdefault('timeout', {})['connect'] = policy.connect_timeout
    async def async_connection_budget(request):
        connection_budget(request)
    async with AsyncExitStack() as stack:
        timeout = http.Timeout(policy.first_content_timeout, connect=policy.connect_timeout)
        local = urlsplit(config.base_url).hostname in {'localhost', '127.0.0.1', '::1', 'host.docker.internal'}
        sync_client = stack.enter_context(http.Client(timeout=timeout, trust_env=not local, event_hooks={'request': [connection_budget]}))
        async_client = await stack.enter_async_context(http.AsyncClient(timeout=timeout, trust_env=not local, event_hooks={'request': [async_connection_budget]}))
        common = dict(model=config.model, api_key=key, base_url=config.base_url,
                      max_tokens=config.max_output_tokens, max_retries=0,
                      http_client=sync_client, http_async_client=async_client,
                      timeout=policy.first_content_timeout, cache=False)
        if config.reasoning_effort is not None:
            common['reasoning_effort'] = config.reasoning_effort
        if config.protocol == 'openai':
            model = ChatOpenAI(**common, use_responses_api=False, stream_usage=True, http_socket_options=())
        else:
            model = ChatAnthropic(**common)
        yield model


def error_code(error: Exception) -> str:
    if isinstance(error, ModelConfigError):
        return 'configuration'
    if isinstance(error, (TimeoutError, httpx.TimeoutException, httpx2.TimeoutException, openai.APITimeoutError, anthropic.APITimeoutError)):
        return 'timeout'
    if isinstance(error, (httpx.NetworkError, httpx2.NetworkError, openai.APIConnectionError, anthropic.APIConnectionError)):
        return 'unavailable'
    status = getattr(error, 'status_code', None)
    if status in (401, 403):
        return 'authentication'
    if status == 429:
        return 'rate_limit'
    if status in (408, 409) or (isinstance(status, int) and status >= 500):
        return 'unavailable'
    if isinstance(error, (ValidationError, OutputParserException)):
        return 'invalid_response'
    if isinstance(error, (ValueError, TypeError)) or (isinstance(status, int) and 400 <= status < 500):
        return 'invalid_request'
    return 'provider_error'


class ModelManager:
    def __init__(self, settings: ModelSettings, *, factory=official_model):
        self.settings = settings
        self._factory = factory

    def public_models(self):
        return self.settings.public_models()

    def _prepare(self, messages, model_id, capability=None):
        request_id = uuid4().hex
        try:
            model = self.settings.select(model_id)
        except ModelConfigError:
            raise LLMError('invalid_model', request_id) from None
        if capability and not getattr(model.capabilities, capability):
            raise LLMError('unsupported', request_id)
        try:
            if not isinstance(messages, (list, tuple)) or not 1 <= len(messages) <= 100:
                raise ValueError('invalid message list')
            parsed = [m if isinstance(m, Message) else Message.model_validate(m) for m in messages]
            if sum(len(m.content) for m in parsed) > 1000000:
                raise ValueError('input size exceeds limit')
        except (ValidationError, ValueError, TypeError):
            raise LLMError('invalid_input', request_id) from None
        # These are input limits, not token/context estimates. Unknown capacity stays unknown.
        return model, [m.model_dump() for m in parsed], request_id

    async def _retry(self, error, attempt, request_id, *, started=False):
        code = error_code(error)
        logger.warning('llm request_id=%s attempt=%d code=%s', request_id, attempt + 1, code)
        if started or code not in {'timeout', 'rate_limit', 'unavailable'} or attempt >= self.settings.policy.retries:
            raise LLMError(code, request_id) from None
        await asyncio.sleep(self.settings.policy.retry_delay * (2 ** attempt))

    @staticmethod
    def _usage(message):
        usage = getattr(message, 'usage_metadata', None)
        if not usage:
            return None
        # Only expose observed counters, never arbitrary provider metadata.
        fields = ('input_tokens', 'output_tokens', 'total_tokens')
        if all(type(usage.get(k)) is int and usage[k] >= 0 for k in fields):
            return {k: usage[k] for k in fields}
        return None

    async def generate(self, messages, *, model_id=None) -> Generation:
        return await self._invoke(messages, model_id=model_id)

    async def structured(self, messages, schema: type[BaseModel], *, model_id=None) -> Generation:
        if not isinstance(schema, type) or not issubclass(schema, BaseModel):
            raise LLMError('invalid_schema', uuid4().hex)
        return await self._invoke(messages, model_id=model_id, schema=schema)

    async def tool_call(self, messages, tools: list[type[BaseModel]], *, model_id=None) -> Generation:
        # Compatibility probe only: validate declarations/arguments, never execute tools.
        if (not isinstance(tools, list) or not 1 <= len(tools) <= 16
                or any(not isinstance(t, type) or not issubclass(t, BaseModel) for t in tools)
                or len({t.__name__ for t in tools}) != len(tools)):
            raise LLMError('invalid_tools', uuid4().hex)
        return await self._invoke(messages, model_id=model_id, tools=tuple(tools))

    async def _invoke(self, messages, *, model_id=None, schema=None, tools=None):
        capability = 'structured_output' if schema else ('tools' if tools else None)
        spec, prompt, request_id = self._prepare(messages, model_id, capability)
        policy = self.settings.policy
        try:
            async with asyncio.timeout(policy.total_timeout):
                for attempt in range(policy.retries + 1):
                    try:
                        async with self._factory(spec, policy) as model:
                            runnable = model
                            if schema:
                                runnable = model.with_structured_output(schema, method=spec.capabilities.structured_method, include_raw=True)
                            elif tools:
                                runnable = model.bind_tools(list(tools))
                            with tracing_context(enabled=False):
                                async with asyncio.timeout(policy.first_content_timeout):
                                    response = await runnable.ainvoke(prompt)
                            parsed = None
                            calls = ()
                            if schema:
                                if not isinstance(response, dict) or response.get('parsing_error') or response.get('parsed') is None:
                                    raise OutputParserException('Invalid structured response')
                                parsed = schema.model_validate(response['parsed'])
                                response = response.get('raw')
                            if not isinstance(response, AIMessage):
                                raise OutputParserException('Invalid message response')
                            if tools:
                                declared = {t.__name__: t for t in tools}
                                validated = []
                                if response.invalid_tool_calls:
                                    raise OutputParserException('Invalid tool calls')
                                for call in response.tool_calls:
                                    if call['name'] not in declared:
                                        raise OutputParserException('Undeclared tool')
                                    args = declared[call['name']].model_validate(call['args']).model_dump()
                                    validated.append({'name': call['name'], 'args': args, 'id': call['id']})
                                calls = tuple(validated)
                            text = response.text
                            if not schema and not calls and not text.strip():
                                raise OutputParserException('Empty model response')
                            usage = self._usage(response)
                            return Generation(spec.id, request_id, text, usage, 'actual' if usage else 'unknown', parsed, calls)
                    except asyncio.CancelledError:
                        raise
                    except Exception as error:
                        await self._retry(error, attempt, request_id)
        except TimeoutError:
            raise LLMError('timeout', request_id) from None

    async def stream(self, messages, *, model_id=None, response_schema=None):
        """Consumer must close the iterator (use aclosing), including on early exit.

        The absolute budget includes consumer pauses and is checked at the next pull.
        No timer context spans yield: it must never cancel the consumer's own task.
        """
        spec, prompt, request_id = self._prepare(messages, model_id, 'streaming')
        if response_schema is not None:
            if not isinstance(response_schema,type) or not issubclass(response_schema,BaseModel):
                raise LLMError('invalid_schema',request_id)
            if (not spec.capabilities.structured_output or spec.protocol!='openai'
                    or spec.capabilities.structured_method!='json_schema'):
                raise LLMError('unsupported',request_id)
        policy = self.settings.policy
        loop = asyncio.get_running_loop()
        deadline = loop.time() + policy.total_timeout
        started = False

        def remaining(until=deadline):
            budget = min(deadline, until) - loop.time()
            if budget <= 0:
                raise TimeoutError
            return budget

        async def next_chunk(chunks, until=deadline):
            with tracing_context(enabled=False):
                async with asyncio.timeout(remaining(until)):
                    return await anext(chunks)

        try:
            for attempt in range(policy.retries + 1):
                try:
                    async with AsyncExitStack() as stack:
                        async with asyncio.timeout(remaining()):
                            model = await stack.enter_async_context(self._factory(spec, policy))
                        if response_schema is not None:
                            # LangChain's public sequence first step is the bound chat
                            # model with response_format. Stream raw chunks rather than
                            # its partial JSON parser, then validate the complete JSON.
                            structured=model.with_structured_output(response_schema.model_json_schema(),
                                                                     method='json_schema',include_raw=False)
                            if not isinstance(structured,RunnableSequence):
                                raise OutputParserException('Unsupported structured stream adapter')
                            model=structured.first
                        usage = None
                        finish_reason='unknown'
                        def check_finish(chunk):
                            nonlocal finish_reason
                            if response_schema is None:
                                return
                            reason=getattr(chunk,'response_metadata',{}).get('finish_reason')
                            if reason is not None:
                                if reason!='stop':
                                    raise OutputParserException('Structured stream did not finish normally')
                                finish_reason='stop'
                        chunks = await stack.enter_async_context(aclosing(model.astream(prompt)))
                        first_deadline = min(deadline, loop.time() + policy.first_content_timeout)
                        while True:
                            try:
                                chunk = await next_chunk(chunks, first_deadline)
                            except StopAsyncIteration:
                                raise OutputParserException('Empty model stream') from None
                            usage = self._usage(chunk) or usage
                            check_finish(chunk)
                            if chunk.text:
                                started = True
                                break
                        yield StreamDelta(spec.id, request_id, text=chunk.text)
                        while True:
                            try:
                                chunk = await next_chunk(chunks)
                            except StopAsyncIteration:
                                break
                            usage = self._usage(chunk) or usage
                            check_finish(chunk)
                            if chunk.text:
                                yield StreamDelta(spec.id, request_id, text=chunk.text)
                        yield StreamDelta(spec.id, request_id, done=True, usage=usage,
                                          usage_source='actual' if usage else 'unknown',finish_reason=finish_reason)
                        return
                except asyncio.CancelledError:
                    raise
                except Exception as error:
                    async with asyncio.timeout(remaining()):
                        await self._retry(error, attempt, request_id, started=started)
        except TimeoutError:
            raise LLMError('timeout', request_id) from None
