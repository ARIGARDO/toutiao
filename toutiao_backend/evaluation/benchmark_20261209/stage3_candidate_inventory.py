"""Index prior local candidates; does not certify relevance, synthesize labels, or freeze a test set."""
import hashlib,json,sys
from pathlib import Path
root=Path(__file__).resolve().parents[3]
docs=root/'docs/s05'
sources=[docs/'candidate-seven-improved.json']+[docs/f'candidate-batch{i}.json' for i in range(2,8)]
rows=[]
for source in sources:
 data=json.loads(source.read_text())
 # Match the pre-existing inventory's documented 6 + 20*5 + 14 selection.
 if source.name=='candidate-seven-improved.json': data=data[:6]
 for index,item in enumerate(data):
  if item.get('review_status') not in ('candidate','unreviewed'): raise ValueError('unexpected review status')
  rows.append({'candidate_id':item['candidate_id'],'source':str(source.relative_to(root)), 'source_sha256':hashlib.sha256(source.read_bytes()).hexdigest(), 'source_index':index,'review_status':'unreviewed','answerability':'unknown','relevance_grade':None,'split':None,'event_group':None})
if len(rows)!=120 or len({x['candidate_id'] for x in rows})!=120: raise ValueError('candidate inventory mismatch')
with Path(sys.argv[1]).open('x',encoding='utf-8') as f:
 for row in rows: f.write(json.dumps(row,ensure_ascii=False)+'\n')
print(json.dumps({'candidates':len(rows),'verified':0,'unverified':len(rows),'deduplication':'unverified','coverage':'not established','dataset':'inventory only; not a frozen evaluation set'}))
