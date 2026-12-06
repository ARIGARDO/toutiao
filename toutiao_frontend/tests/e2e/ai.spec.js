import { test, expect } from '@playwright/test';
import http from 'node:http';

let server, port, requests, disconnected, title, deleted;
test.beforeAll(async () => {
  requests=[]; disconnected=0; title='测试会话'; deleted=false;
  server=http.createServer((req,res)=>{
    res.setHeader('Access-Control-Allow-Origin','*');
    res.setHeader('Access-Control-Allow-Headers','Authorization,Content-Type,Idempotency-Key');
    res.setHeader('Access-Control-Allow-Methods','GET,POST,PATCH,DELETE,OPTIONS');
    if(req.method==='OPTIONS'){res.writeHead(204).end();return;}
    const chunks=[];req.on('data',v=>chunks.push(v));req.on('end',()=>{
      const body=Buffer.concat(chunks).toString(); requests.push({url:req.url,method:req.method,body,auth:req.headers.authorization});
      const json=value=>{res.setHeader('Content-Type','application/json');res.end(JSON.stringify(value));};
      if(req.url.endsWith('/models')) return json({models:[{id:'agnes-flash'}]});
      if(req.url.endsWith('/conversations') && req.method==='POST') return json({id:'fixture'});
      if(req.url.endsWith('/conversations')) return json({conversations:deleted?[]:[{id:'fixture',title}]});
      if(req.url.endsWith('/stream')) {
        res.writeHead(200,{'Content-Type':'text/event-stream','Cache-Control':'no-cache'});
        const event=(name,data)=>`event: ${name}\ndata: ${JSON.stringify(data)}\n\n`;
        if (body.includes('限流测试')) { res.end(event('error',{code:'rate_limited'})); return; }
        res.write(event('start',{})+event('delta',{text:'<img src=x onerror=alert(1)>临时文字',provisional:true}));
        const slow=body.includes('停止测试');
        let ended=false;
        res.on('close',()=>{if (!ended) disconnected++;});
        setTimeout(()=>{ended=true;res.end(event('done',{result:{status:'complete',answer:'安全回答 [E1]',citations:[]}}));},slow?3000:200);
        return;
      }
      if(req.url.endsWith('/fixture') && req.method==='PATCH') {title=JSON.parse(body).title;return json({ok:true});}
      if(req.url.endsWith('/fixture') && req.method==='DELETE') {deleted=true;res.writeHead(204).end();return;}
      if(req.url.endsWith('/fixture')) return json({messages:[{id:'1',role:'assistant',content:'安全回答 [E1]',citations:[{label:'E1',title:'测试新闻',news_id:1,snapshot:true}]}]});
      return json({});
    });
  });
  await new Promise(resolve=>server.listen(0,'127.0.0.1',resolve));port=server.address().port;
});

test('stop aborts the active HTTP stream and never presents it as complete', async ({page})=>{
  await page.addInitScript(()=>localStorage.setItem('user',JSON.stringify({token:'synthetic-browser-token',isLogin:true})));
  await page.route('http://127.0.0.1:8000/**',route=>route.continue({url:route.request().url().replace('127.0.0.1:8000',`127.0.0.1:${port}`)}));
  await page.goto('http://127.0.0.1:5173/aichat');
  await page.getByPlaceholder('请输入问题...').fill('停止测试');
  await page.getByRole('button',{name:'发送'}).click();
  await expect(page.getByText('生成中，内容尚未校验')).toBeVisible();
  const before=disconnected;
  await page.getByRole('button',{name:'停止'}).click();
  await expect(page.getByText('已停止接收，服务端状态待确认；以下内容未经校验')).toBeVisible();
  await expect(page.getByText('<img src=x onerror=alert(1)>临时文字')).toBeVisible();
  await expect(page.locator('.plain-message img')).toHaveCount(0);
  await expect.poll(()=>disconnected).toBeGreaterThan(before);
});
test('rate limit error is visible without a completed answer', async ({page})=>{
  await page.addInitScript(()=>localStorage.setItem('user',JSON.stringify({token:'synthetic-browser-token',isLogin:true})));
  await page.route('http://127.0.0.1:8000/**',route=>route.continue({url:route.request().url().replace('127.0.0.1:8000',`127.0.0.1:${port}`)}));
  await page.goto('http://127.0.0.1:5173/aichat');
  await page.getByPlaceholder('请输入问题...').fill('限流测试');
  await page.getByRole('button',{name:'发送'}).click();
  await expect(page.getByText('请求过于频繁，请稍后重试')).toBeVisible();
  await expect(page.locator('.citation')).toHaveCount(0);
});
test.afterAll(async()=>{await new Promise(resolve=>server.close(resolve));});
test('controlled HTTP SSE renders text safely and preserves scoped request', async ({page})=>{
  await page.addInitScript(()=>localStorage.setItem('user',JSON.stringify({token:'synthetic-browser-token',isLogin:true})));
  await page.route('http://127.0.0.1:8000/**',route=>route.continue({url:route.request().url().replace('127.0.0.1:8000',`127.0.0.1:${port}`)}));
  await page.goto('http://127.0.0.1:5173/aichat?news_id=1');
  await page.getByPlaceholder('请输入问题...').fill('这篇新闻说了什么？');
  await page.getByRole('button',{name:'发送'}).click();
  await expect(page.getByText('<img src=x onerror=alert(1)>临时文字')).toBeVisible();
  await expect(page.locator('.plain-message img')).toHaveCount(0);
  await expect(page.getByText('安全回答 [E1]')).toBeVisible();
  const sent=requests.filter(x=>x.url.endsWith('/stream')).at(-1);
  expect(sent.method).toBe('POST');expect(sent.auth).toBe('synthetic-browser-token');
  expect(JSON.parse(sent.body).news_id).toBe(1);
  await expect(page.getByText('历史引用快照，来源当前状态未知')).toBeVisible();
});

test('scope switch, follow-up, regeneration and history over controlled HTTP', async ({page})=>{
  await page.addInitScript(()=>localStorage.setItem('user',JSON.stringify({token:'synthetic-browser-token',isLogin:true})));
  await page.route('http://127.0.0.1:8000/**',route=>route.continue({url:route.request().url().replace('127.0.0.1:8000',`127.0.0.1:${port}`)}));
  await page.goto('http://127.0.0.1:5173/aichat?news_id=2');
  await page.getByText('全部新闻',{exact:true}).click();
  await page.getByPlaceholder('请输入问题...').fill('第一轮中文');
  const firstDone=page.waitForResponse(r=>r.request().method()==='POST' && r.url().endsWith('/stream'));
  await page.getByRole('button',{name:'发送'}).click();
  expect(await (await firstDone).text()).toContain('event: done');
  await expect(page.getByText('安全回答 [E1]')).toBeVisible();
  const first=requests.filter(x=>x.url.endsWith('/stream')).at(-1);
  expect(JSON.parse(first.body).news_id).toBe(null);
  await page.getByText('当前新闻',{exact:true}).click();
  await page.getByPlaceholder('请输入问题...').fill('后续问题');
  const secondDone=page.waitForResponse(r=>r.request().method()==='POST' && r.url().endsWith('/stream'));
  await page.getByRole('button',{name:'发送'}).click();
  expect(await (await secondDone).text()).toContain('event: done');
  await expect(page.getByText('安全回答 [E1]')).toBeVisible();
  const second=requests.filter(x=>x.url.endsWith('/stream')).at(-1);
  expect(JSON.parse(second.body).news_id).toBe(2);
  const regenerated=page.waitForResponse(r=>r.request().method()==='POST' && r.url().endsWith('/regenerate/stream'));
  await page.getByRole('button',{name:'重新生成'}).click();
  expect(await (await regenerated).text()).toContain('event: done');
  await expect(page.getByText('安全回答 [E1]')).toBeVisible();
  expect(requests.some(x=>x.url.endsWith('/regenerate/stream'))).toBeTruthy();
});

test('controlled conversation create, rename, switch and delete', async ({page})=>{
  await page.addInitScript(()=>localStorage.setItem('user',JSON.stringify({token:'synthetic-browser-token',isLogin:true})));
  await page.route('http://127.0.0.1:8000/**',route=>route.continue({url:route.request().url().replace('127.0.0.1:8000',`127.0.0.1:${port}`)}));
  await page.goto('http://127.0.0.1:5173/aichat');
  await page.getByRole('button',{name:'新建会话'}).click();
  await expect(page.getByRole('button',{name:'重命名'})).toBeVisible();
  page.once('dialog',dialog=>dialog.accept('新会话标题'));
  await page.getByRole('button',{name:'重命名'}).click();
  await expect(page.locator('select option[value="fixture"]')).toHaveText('新会话标题');
  await page.locator('select').selectOption('');
  await page.locator('select').selectOption('fixture');
  await expect(page.getByText('历史引用快照，来源当前状态未知')).toBeVisible();
  await page.getByRole('button',{name:'删除',exact:true}).click();
  await page.getByRole('button',{name:'确认'}).click();
  await expect(page.getByRole('button',{name:'重命名'})).toHaveCount(0);
  expect(deleted).toBe(true);
});

test('malicious historical answer and source title remain plain DOM text', async ({page})=>{
  await page.addInitScript(()=>localStorage.setItem('user',JSON.stringify({token:'synthetic-browser-token',isLogin:true})));
  const malicious='<img src=x onerror="window.s05Xss=1">';
  await page.route('http://127.0.0.1:8000/**',route=>{
    const url=route.request().url();
    if (route.request().method()==='GET' && url.endsWith('/conversations/fixture')) {
      return route.fulfill({status:200,headers:{'Access-Control-Allow-Origin':'*'},contentType:'application/json',
        body:JSON.stringify({messages:[{id:'xss',role:'assistant',content:malicious,
          citations:[{label:'E1',news_id:1,title:malicious,snapshot:true}]}]})});
    }
    return route.continue({url:url.replace('127.0.0.1:8000',`127.0.0.1:${port}`)});
  });
  deleted=false;
  await page.goto('http://127.0.0.1:5173/aichat');
  await page.locator('select').selectOption('fixture');
  await expect(page.locator('.plain-message')).toHaveText(malicious);
  await expect(page.locator('.citation button')).toHaveText(`E1 · ${malicious}`);
  await expect(page.locator('.plain-message img, .citation img')).toHaveCount(0);
  expect(await page.evaluate(()=>window.s05Xss)).toBeUndefined();
});
