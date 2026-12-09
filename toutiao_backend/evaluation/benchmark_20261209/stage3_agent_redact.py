"""Make shareable task records from restricted raw Agent results; answers and tool arguments remain private."""
import json,sys
from pathlib import Path
allowed=('kind','id','category','split','method','status','reason','success','route','budget','error','elapsed_seconds','calls','input_tokens','output_tokens','usage_unknown','reserved_total_cny','used_tools','tool_selection_ok','invalid_calls','termination_ok')
with Path(sys.argv[2]).open('x',encoding='utf8') as out:
 for line in Path(sys.argv[1]).read_text().splitlines():
  row=json.loads(line)
  if row.get('kind')=='task': out.write(json.dumps({k:row[k] for k in allowed if k in row},ensure_ascii=False)+'\n')
