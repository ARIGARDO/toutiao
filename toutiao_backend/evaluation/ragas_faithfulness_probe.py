"""Real RAGAS algorithm through admitted lifecycle; synthetic fake only."""
import os
os.environ['RAGAS_DO_NOT_TRACK']='true'; os.environ['LANGSMITH_TRACING']='false'
import socket

def blocked(*args,**kwargs): raise RuntimeError('network disabled')
socket.create_connection=blocked; socket.socket.connect=blocked
import asyncio
import tempfile
from pathlib import Path
from contextlib import asynccontextmanager
from types import SimpleNamespace
from unittest.mock import AsyncMock
from langchain_core.messages import AIMessage
from evaluation.budget_guard import CallBudget,guarded_manager
from evaluation.ragas_faithfulness import _faithfulness_admitted,faithfulness
from services.chat.execution import ChatExecution
from services.chat.limits import ChatLimiter
from tests.test_llm_conf import settings

async def main():
    calls=[]
    class Fake:
        def with_structured_output(self,schema,**kwargs): self.schema=schema; return self
        async def ainvoke(self,prompt):
            calls.append(self.schema.__name__)
            if self.schema.__name__=='StatementGeneratorOutput': parsed=self.schema(statements=['人工事实'])
            elif self.schema.__name__=='NLIStatementOutput': parsed=self.schema.model_validate(
                {'statements':[{'statement':'人工事实','reason':'人工证据支持','verdict':1}]})
            else: raise AssertionError('unexpected schema')
            return {'parsed':parsed,'raw':AIMessage(content='synthetic',usage_metadata={'input_tokens':20,'output_tokens':10,'total_tokens':30})}
    @asynccontextmanager
    async def factory(spec,policy):
        assert policy.retries==0
        yield Fake()
    redis=SimpleNamespace(eval=AsyncMock(side_effect=['accepted',1,1,1,1,1]))
    limiter=ChatLimiter(redis)
    requests=SimpleNamespace(claim=AsyncMock(return_value={'id':'request'}),transition=AsyncMock(),
                             read=AsyncMock(return_value={'status':'completed'}))
    with tempfile.TemporaryDirectory() as tmp:
        budget=CallBudget(Path(tmp)/'journal',max_calls=2,max_cost='1',input_price='1',output_price='1',
                          input_reserve=8192,output_reserve=2048,model_id='test')
        try:
            manager=guarded_manager(settings(),budget,factory=factory)
            try: await faithfulness()
            except PermissionError: pass
            else: raise AssertionError('standalone must fail closed')
            async def operation(request_id,capability):
                value=await _faithfulness_admitted(manager=manager,capability=capability,question='人工问题',
                                                  response='人工回答',contexts=['人工证据'])
                return {'status':'complete','value':value}
            result=await ChatExecution(requests,limiter).run(1,'synthetic','test-key-0000001',{},operation,
                                                            with_admission=True,with_capability=True)
            assert result['result']['value']==1.0 and budget.calls==2 and len(calls)==2
            print('RAGAS 0.4.4 faithfulness: 1.0 fake model calls: 2; admitted lifecycle: PASS')
            print('socket blocked; telemetry disabled; actual model: NOT RUN')
        finally: budget.close()

if __name__=='__main__': asyncio.run(main())
