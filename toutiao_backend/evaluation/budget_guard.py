"""Fail-closed per-process model call budget for isolated evaluation only."""
import asyncio
import json
import os
from contextlib import asynccontextmanager
from decimal import Decimal, InvalidOperation
from services.llm import ModelManager, official_model
from services.rag.budget import ConservativeCounter


class BudgetExceeded(RuntimeError): pass


class CallBudget:
    def __init__(self, journal_path, *, max_calls, max_cost, input_price, output_price,
                 input_reserve, output_reserve, model_id):
        if not isinstance(model_id,str) or not model_id.strip(): raise ValueError('priced model id required')
        self.model_id=model_id
        if type(max_calls) is not int or max_calls<=0 or any(type(x) is not int or x<=0 for x in (input_reserve,output_reserve)):
            raise ValueError('positive call and token limits required')
        try:
            if any(x is None for x in (max_cost,input_price,output_price)): raise ValueError('known prices and budget required')
            self.maximum,self.input_price,self.output_price=(Decimal(str(x)) for x in (max_cost,input_price,output_price))
        except (InvalidOperation,TypeError): raise ValueError('invalid budget') from None
        if any(not x.is_finite() or x<0 for x in (self.maximum,self.input_price,self.output_price)):
            raise ValueError('invalid budget')
        self.charge=(Decimal(input_reserve)*self.input_price+Decimal(output_reserve)*self.output_price)/Decimal(1000000)
        self.input_reserve=input_reserve; self.output_reserve=output_reserve
        self.max_calls=max_calls; self.calls=0; self.reserved=Decimal(0); self.lock=asyncio.Lock(); self.invoke_lock=asyncio.Lock(); self.stopped=False
        fd=os.open(journal_path,os.O_WRONLY|os.O_CREAT|os.O_EXCL,0o600)
        self.file=os.fdopen(fd,'w',encoding='utf8'); os.fchmod(self.file.fileno(),0o600)

    async def reserve(self):
        async with self.lock:
            if self.stopped or self.calls>=self.max_calls or self.reserved+self.charge>self.maximum:
                raise BudgetExceeded('call budget exceeded')
            calls=self.calls+1; reserved=self.reserved+self.charge
            try:
                self.file.write(json.dumps({'calls':calls,'reserved_cost':str(reserved)})+'\n')
                self.file.flush(); os.fsync(self.file.fileno())
            except BaseException:
                self.stopped=True
                raise
            self.calls=calls; self.reserved=reserved

    def close(self): self.file.close()


    async def record_usage(self,usage):
        async with self.lock:
            if (not isinstance(usage,dict) or any(type(usage.get(k)) is not int or usage[k]<0
                    for k in ('input_tokens','output_tokens'))):
                self.stopped=True; data={'usage':'unknown','stopped':True}
            else:
                actual=(Decimal(usage['input_tokens'])*self.input_price+Decimal(usage['output_tokens'])*self.output_price)/Decimal(1000000)
                if usage['input_tokens']>self.input_reserve or usage['output_tokens']>self.output_reserve:
                    self.stopped=True
                data={'input_tokens':usage['input_tokens'],'output_tokens':usage['output_tokens'],
                      'actual_cost_estimate':str(actual),'stopped':self.stopped}
            try:
                self.file.write(json.dumps(data)+'\n'); self.file.flush(); os.fsync(self.file.fileno())
            except BaseException:
                self.stopped=True
                raise


class MeteredManager(ModelManager):
    def __init__(self,settings,*,factory,budget):
        super().__init__(settings,factory=factory); self.budget=budget

    async def _invoke(self,*args,**kwargs):
        async with self.budget.invoke_lock:
            spec=self.settings.select(kwargs.get('model_id'))
            if spec.id!=self.budget.model_id:
                raise BudgetExceeded('model has no approved price')
            messages=args[0] if args else kwargs.get('messages')
            parsed=[m.model_dump() if hasattr(m,'model_dump') else m for m in messages]
            counter=ConservativeCounter()
            estimate=counter.messages(parsed).tokens+512
            schema=kwargs.get('schema')
            if schema is not None:
                estimate+=counter.text(json.dumps(schema.model_json_schema(),ensure_ascii=False))+64
            for tool in kwargs.get('tools') or ():
                estimate+=counter.text(json.dumps(tool.model_json_schema(),ensure_ascii=False))+64
            if estimate>self.budget.input_reserve:
                raise BudgetExceeded('estimated input exceeds reservation')
            try:
                value=await super()._invoke(*args,**kwargs)
            except BaseException:
                await self.budget.record_usage(None)
                raise
            await self.budget.record_usage(value.usage if value.usage_source=='actual' else None)
            return value

    async def stream(self,*args,**kwargs):
        # Streaming usage may be absent on interruption; forbid it in evaluation.
        raise PermissionError('streaming evaluation is not enabled')
        yield


def guarded_manager(settings, budget, *, factory=official_model):
    """Estimate-only reservations; unknown observed usage stops subsequent calls."""
    if not isinstance(budget,CallBudget): raise ValueError('call budget required')
    policy=settings.policy.model_copy(update={'retries':0})
    settings=settings.model_copy(update={'policy':policy})
    spec=settings.select(budget.model_id)
    if spec.max_output_tokens>budget.output_reserve:
        raise ValueError('output reserve below configured output')
    # This is only a mock reservation; 8192 application estimates do not prove
    # a provider-side token bound or a monetary cap.
    if budget.input_reserve<8192: raise ValueError('input reserve must cover application limit')
    @asynccontextmanager
    async def guarded(spec,call_policy):
        await budget.reserve()
        async with factory(spec,call_policy) as model: yield model
    return MeteredManager(settings,factory=guarded,budget=budget)
