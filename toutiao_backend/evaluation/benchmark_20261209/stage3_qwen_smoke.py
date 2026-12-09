"""Two-call compatibility smoke, using provider maximum input for conservative reservation."""
import asyncio,json,os,sys
from pathlib import Path
sys.path.insert(0,str(Path(__file__).resolve().parents[2]))
from config.llm_conf import load_model_settings
from evaluation.budget_guard import CallBudget,guarded_manager
from services.rag.generation import answer_model_settings
from scripts.llm_smoke import SmokeAnswer,EchoProbe

HERE=Path(__file__).resolve().parent
async def main():
 settings=load_model_settings(); spec=settings.select('qwen-bailian')
 if spec.model!='qwen4-35b-a3b': raise ValueError('model mismatch')
 settings=answer_model_settings(settings,model_id=spec.id,output_tokens=2048,declared_provider_max_output=65536)
 # Documentation: maximum input is 991k non-thinking / 983k thinking; output is capped at 2048.
 # This bounds reservation by published prices, not account fees, provider errors, or exchange-rate changes.
 budget=CallBudget(HERE/'stage3-smoke-journal.jsonl',max_calls=2,max_cost='0.81',input_price='0.4',output_price='2.4',input_reserve=991000,output_reserve=2048,model_id=spec.id)
 manager=guarded_manager(settings,budget)
 fd=os.open(HERE/'stage3-smoke-private.jsonl',os.O_WRONLY|os.O_CREAT|os.O_EXCL,0o600)
 try:
  with os.fdopen(fd,'w',encoding='utf8') as out:
   for mode in ('structured','tools'):
    if budget.stopped: break
    try:
     if mode=='structured':
      result=await manager.structured([{'role':'user','content':'Artificial test. Return a JSON object with value set to ok.'}],SmokeAnswer,model_id=spec.id)
      ok=result.structured is not None and result.structured.value=='ok'
     else:
      result=await manager.tool_call([{'role':'user','content':'Artificial test. Call EchoProbe with value ok. Do not answer in prose.'}],[EchoProbe],model_id=spec.id)
      ok=bool(result.tool_calls)
     record={'mode':mode,'status':'ok' if ok else 'failed','usage':result.usage,'usage_source':result.usage_source,'budget_stopped':budget.stopped}
    except Exception as exc:
     record={'mode':mode,'status':'error','error_type':type(exc).__name__,'error_code':getattr(exc,'code',None),'budget_stopped':budget.stopped}
    out.write(json.dumps(record,ensure_ascii=False)+'\n'); out.flush(); os.fsync(out.fileno())
    print(json.dumps(record,ensure_ascii=False),flush=True)
 finally: budget.close()
if __name__=='__main__': asyncio.run(main())
