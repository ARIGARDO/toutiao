"""Run only in an isolated RAGAS environment using artificial content, no network."""
import os
os.environ['RAGAS_DO_NOT_TRACK']='true'
os.environ['LANGSMITH_TRACING']='false'
import socket

def blocked(*args,**kwargs):
    raise RuntimeError('network disabled for offline probe')
socket.create_connection=blocked
socket.socket.connect=blocked

import asyncio
import importlib.metadata as metadata
from ragas import EvaluationDataset, SingleTurnSample
from ragas.metrics.collections import NonLLMStringSimilarity
from ragas.llms import LangchainLLMWrapper
from langchain_core.language_models.fake_chat_models import FakeListChatModel
from langchain_core.prompt_values import StringPromptValue
from evaluation.ragas_adapter import prepare_ragas_samples

async def main():
    rows=[{'id':'synthetic-1','status':'ok','answerable':True,'question':'人工问题',
           'response':'人工回答','reference_answer':'人工回答','retrieved_contexts':['人工证据']}]
    mapped=prepare_ragas_samples(rows,dataset_factory=lambda samples: EvaluationDataset(
        samples=[SingleTurnSample(**sample) for sample in samples]))
    assert len(mapped['dataset'])==1
    score=(await NonLLMStringSimilarity().ascore(reference='人工回答',response='人工回答')).value
    assert score==1.0
    adapter=LangchainLLMWrapper(FakeListChatModel(responses=['人工模拟回答']))
    result=adapter.generate_text(StringPromptValue(text='人工问题'))
    assert result.generations[0][0].text=='人工模拟回答'
    versions={package:metadata.version(package) for package in ('ragas','langchain-core','langchain-openai','pydantic','rapidfuzz')}
    print('versions:',versions)
    print('dataset_mapping: PASS; non_llm_similarity:',score,'; fake_langchain_adapter: PASS')
    print('common socket connects: blocked; real_provider: NOT RUN; semantic_judges: NOT RUN')

if __name__=='__main__': asyncio.run(main())
