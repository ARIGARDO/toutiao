import os,sys,subprocess,uuid,time,socket,re
from pathlib import Path
from dotenv import dotenv_values
import pymysql
root=Path(__file__).resolve().parents[2]; (root/'docs/s05').mkdir(parents=True,exist_ok=True)
data=dotenv_values(root/'.env'); pw=data['MYSQL_ROOT_PASSWORD']; name='s05_browser_'+uuid.uuid4().hex[:12]
conn=pymysql.connect(host='127.0.0.1',port=3306,user='root',password=pw,autocommit=True)
source=data.get('DB_NAME') or 'news_app'
if not re.fullmatch(r'[A-Za-z0-9_]+',source): raise ValueError('invalid source schema')
env=os.environ.copy();env.update(DB_HOST='127.0.0.1',DB_PORT='3306',DB_NAME=name,DB_USER='root',DB_PASSWORD=pw,APP_DEBUG='False')
server=None; created=False; status=1
try:
  with socket.socket() as probe:
    probe.bind(('127.0.0.1',8000))
  with conn.cursor() as c:
    c.execute(f'CREATE DATABASE `{name}` CHARACTER SET utf8mb4');created=True
    for table in ('user','user_token'):c.execute(f'CREATE TABLE `{name}`.`{table}` LIKE `{source}`.`{table}`')
  with open(root/'docs/s05/playwright-isolated-server.txt','w') as log:
    server=subprocess.Popen([str(root/'toutiao_backend/.venv/bin/python'),'-m','uvicorn','tests.e2e_fixture_server:app','--host','127.0.0.1','--port','8000'],cwd=root/'toutiao_backend',env=env,stdout=log,stderr=subprocess.STDOUT)
    for _ in range(80):
      if server.poll() is not None: raise RuntimeError('fixture server failed')
      try:
        s=socket.create_connection(('127.0.0.1',8000),timeout=.2);s.close();break
      except OSError:time.sleep(.25)
    else:raise RuntimeError('fixture server did not start')
    env.update(S05_ISOLATED_API='1')
    with open(root/'docs/s05/playwright-isolated.txt','w') as result:
      p=subprocess.run(['npx','playwright','test','tests/e2e/isolated-api.spec.js'],cwd=root/'toutiao_frontend',env=env,stdout=result,stderr=subprocess.STDOUT,timeout=90)
    status=p.returncode
    print('browser exit',status)
finally:
  if server:
    server.terminate()
    try:server.wait(timeout=10)
    except subprocess.TimeoutExpired:server.kill();server.wait()
  if created:
    with conn.cursor() as c:c.execute(f'DROP DATABASE `{name}`')
  conn.close()
sys.exit(status)
