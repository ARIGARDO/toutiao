"""Check Compose structure without daemon access, interpolation, or secrets."""
import json
import subprocess
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def main():
    command=['docker','compose','-f','compose.local.yaml',
             '-f','compose.s05.yaml','config','--no-interpolate','--format','json']
    config=json.loads(subprocess.check_output(command,cwd=ROOT,text=True))
    services=config['services']
    assert {'mysql','redis','qdrant','ai-backend'} <= services.keys()
    backend=services['ai-backend']
    assert {'mysql','redis','qdrant'} <= backend['depends_on'].keys()
    env=backend['environment']
    assert env['DB_HOST']=='mysql' and env['REDIS_HOST']=='redis'
    assert env['AI_INDEX_CONFIG']=='/ai-config/index.json'
    assert env['LLM_CONFIG_PATH']=='/ai-config/llm_models.json'
    assert 'Agnes_API_KEY' not in env and 'AI_RERANKER_PATH' not in env
    assert all(p.get('host_ip')=='127.0.0.1' for p in backend['ports'])
    mounts={v['target']:v for v in backend['volumes']}
    assert mounts['/models']['read_only'] and mounts['/ai-config']['read_only']
    assert 'healthcheck' in backend
    print('S05 Compose structure valid; no daemon or credentials used')


if __name__=='__main__':
    main()
