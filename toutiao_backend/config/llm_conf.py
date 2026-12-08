"""Server-only model allowlist. Configuration contains env names, never API keys."""
import json
import os
import re
from pathlib import Path
from typing import Literal, Mapping
from urllib.parse import urlsplit

from dotenv import load_dotenv
from pydantic import BaseModel, ConfigDict, Field, ValidationError, field_validator, model_validator

BACKEND_ROOT = Path(__file__).resolve().parents[1]


class ModelConfigError(ValueError):
    """Deliberately does not echo untrusted configuration or credentials."""


class StrictConfig(BaseModel):
    model_config = ConfigDict(extra='forbid', frozen=True, strict=True)


class Capabilities(StrictConfig):
    streaming: bool = False
    structured_output: bool = False
    tools: bool = False
    context_window: int | None = Field(default=None, gt=0)
    structured_method: Literal['json_schema', 'function_calling'] | None = None
    token_counter: str = 'unknown'
    source: str = Field(min_length=1)

    @model_validator(mode='after')
    def structured_contract(self):
        if self.structured_output != (self.structured_method is not None):
            raise ValueError('structured output requires an explicit supported method')
        return self


class ModelConfig(StrictConfig):
    id: str = Field(pattern=r'^[A-Za-z0-9][A-Za-z0-9._-]{0,79}$')
    label: str = Field(min_length=1, max_length=100)
    protocol: Literal['openai', 'anthropic']
    model: str = Field(min_length=1, max_length=200)
    base_url: str
    api_key_env: str = Field(pattern=r'^[A-Za-z_][A-Za-z0-9_]*$')
    max_output_tokens: int = Field(gt=0, le=1000000)
    reasoning_effort: Literal['none','low','medium','high'] | None = None
    capabilities: Capabilities

    @field_validator('model', 'label')
    @classmethod
    def nonblank(cls, value):
        if not value.strip() or value != value.strip():
            raise ValueError('empty or padded name')
        return value

    @field_validator('base_url')
    @classmethod
    def safe_url(cls, value):
        parsed = urlsplit(value)
        if (parsed.scheme not in {'https', 'http'} or not parsed.hostname
                or parsed.username or parsed.password or parsed.query or parsed.fragment
                or any(c.isspace() for c in value)):
            raise ValueError('invalid endpoint')
        # Unencrypted endpoints are limited to loopback and the Docker Desktop host gateway.
        if parsed.scheme == 'http' and parsed.hostname not in {'localhost', '127.0.0.1', '::1', 'host.docker.internal'}:
            raise ValueError('non-loopback endpoint requires TLS')
        _ = parsed.port
        return value.rstrip('/')

    @model_validator(mode='after')
    def output_budget(self):
        window = self.capabilities.context_window
        if window is not None and self.max_output_tokens >= window:
            raise ValueError('output must leave input space in the context window')
        return self


class CallPolicy(StrictConfig):
    connect_timeout: float = Field(default=10.0, gt=0, allow_inf_nan=False)
    first_content_timeout: float = Field(default=60.0, gt=0, allow_inf_nan=False)
    total_timeout: float = Field(default=180.0, gt=0, allow_inf_nan=False)
    retries: int = Field(default=2, ge=0, le=2)
    retry_delay: float = Field(default=0.25, ge=0, allow_inf_nan=False)


class ModelSettings(StrictConfig):
    default_model: str
    models: tuple[ModelConfig, ...] = Field(min_length=1)
    policy: CallPolicy = Field(default_factory=CallPolicy)

    @model_validator(mode='after')
    def unique_default(self):
        ids = [model.id for model in self.models]
        if len(set(ids)) != len(ids) or self.default_model not in ids:
            raise ValueError('duplicate model id or unknown default')
        return self

    def select(self, model_id: str | None = None) -> ModelConfig:
        selected = self.default_model if model_id is None else model_id
        if not isinstance(selected, str) or not re.fullmatch(r'[A-Za-z0-9][A-Za-z0-9._-]{0,79}', selected):
            raise ModelConfigError('Invalid model selection')
        for model in self.models:
            if model.id == selected:
                return model
        raise ModelConfigError('Model is not allowed')

    def public_models(self) -> list[dict]:
        return [{'id': model.id, 'label': model.label,
                 'max_output_tokens': model.max_output_tokens,
                 'capabilities': model.capabilities.model_dump(exclude={'source'})}
                for model in self.models]


def load_model_settings(path: str | Path | None = None) -> ModelSettings:
    # Reuse python-dotenv. Existing process environment takes precedence.
    load_dotenv(BACKEND_ROOT / '.env', override=False)
    selected = path if path is not None else os.getenv('LLM_CONFIG_PATH', 'config/llm_models.local.json')
    try:
        config_path = Path(selected)
        if not config_path.is_absolute():
            config_path = BACKEND_ROOT / config_path
        # model_validate_json accepts JSON arrays for immutable tuple fields.
        return ModelSettings.model_validate_json(config_path.read_text(encoding='utf-8'))
    except (OSError, ValueError, TypeError, ValidationError):
        raise ModelConfigError('Model configuration is missing or invalid') from None


def get_api_key(model: ModelConfig, environment: Mapping[str, str] | None = None) -> str:
    value = (os.environ if environment is None else environment).get(model.api_key_env)
    if not isinstance(value, str) or not value.strip() or value != value.strip() or any(c.isspace() for c in value):
        raise ModelConfigError(f'Model credential {model.api_key_env} is missing or invalid')
    return value
