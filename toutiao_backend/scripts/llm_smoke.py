"""S01 standalone entry: artificial prompts only, no database or product API imports."""
import argparse
import asyncio
from contextlib import aclosing
import json
from pathlib import Path
import sys
from typing import Literal

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from pydantic import BaseModel, ConfigDict
from config.llm_conf import ModelConfigError, load_model_settings
from services.llm import LLMError, ModelManager


class SmokeAnswer(BaseModel):
    model_config = ConfigDict(extra='forbid')
    value: Literal['ok']


class EchoProbe(BaseModel):
    """Echo an artificial test value. No tool is actually executed."""
    model_config = ConfigDict(extra='forbid')
    value: str


async def run(args):
    # 根据配置初始化模型服务，用于后续所有模式的实际调用
    service = ModelManager(load_model_settings(args.config))
    # --list：只打印公开的模型白名单，不发起真实请求
    if args.list:
        return {'models': service.public_models()}
    # 除 --list 外都算真实请求，需要 --live 显式授权，避免误触发
    if not args.live:
        raise ModelConfigError('Use --live to authorize a small synthetic model request')
    # 人工合成的测试提示词，仅用于验证 API 兼容性，不涉及真实数据
    prompt = [{'role': 'user', 'content': 'Artificial API compatibility test. Reply with only the word ok.'}]
    # stream / cancel：以流式方式读取分片；cancel 在收到首个非空文本后主动中断
    if args.mode in {'stream', 'cancel'}:
        text = ''; count = 0; terminal = None
        async with aclosing(service.stream(prompt, model_id=args.model)) as stream:
            async for chunk in stream:
                count += 1; text += chunk.text; terminal = chunk
                if args.mode == 'cancel' and chunk.text:
                    break
        # 流式结果：返回分片计数、累计文本、结束标记及 usage 信息
        return {'mode': args.mode, 'model_id': terminal.model_id if terminal else args.model,
                'request_id': terminal.request_id if terminal else None,
                'chunks': count, 'text': text, 'done': terminal.done if terminal else False,
                'cancelled_locally': args.mode == 'cancel',
                'usage': terminal.usage if terminal else None,
                'usage_source': terminal.usage_source if terminal else 'unknown'}
    # structured：要求模型返回可被 SmokeAnswer 校验的结构化 JSON
    if args.mode == 'structured':
        prompt[0]['content'] = 'Artificial test. Return a JSON object with value set to ok.'
        result = await service.structured(prompt, SmokeAnswer, model_id=args.model)
    # tools：要求模型发起 EchoProbe 工具调用，未调用则视为失败
    elif args.mode == 'tools':
        prompt[0]['content'] = 'Artificial compatibility test. Call EchoProbe with value set to ok. Do not answer in prose.'
        result = await service.tool_call(prompt, [EchoProbe], model_id=args.model)
        if not result.tool_calls:
            raise LLMError('tool_probe_no_call', result.request_id)
    # generate：普通文本生成
    else:
        result = await service.generate(prompt, model_id=args.model)
    # 结构化 / 工具 / 生成模式共用的结果汇总
    return {'mode': args.mode, 'model_id': result.model_id, 'request_id': result.request_id,
            'text': result.text, 'structured': result.structured.model_dump() if result.structured else None,
            'tool_calls': result.tool_calls, 'usage': result.usage, 'usage_source': result.usage_source}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--config', help='Server-side JSON config path')
    parser.add_argument('--model', help='Allowlisted model id')
    parser.add_argument('--list', action='store_true', help='Print public allowlist only')
    parser.add_argument('--live', action='store_true')
    parser.add_argument('--mode', choices=['generate','stream','structured','tools','cancel'], default='stream')
    args = parser.parse_args()
    try:
        result = asyncio.run(run(args))
    except (LLMError, ModelConfigError) as error:
        print(json.dumps({'error': str(error), 'code': getattr(error, 'code', 'configuration')}, ensure_ascii=False))
        return 1
    print(json.dumps(result, ensure_ascii=False, indent=2))
    return 0


if __name__ == '__main__':
    raise SystemExit(main())