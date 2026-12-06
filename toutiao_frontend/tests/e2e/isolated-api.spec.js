import {test,expect} from '@playwright/test';
import {randomUUID} from 'node:crypto';
import {readFile} from 'node:fs/promises';

test('isolated real auth, MySQL request completion and cancellation',async ({page,request,browser})=>{
  test.skip(process.env.S05_ISOLATED_API !== '1','requires disposable isolated MySQL/Redis fixture');
  const unexpectedAuth=[];
  const inspectNetwork=req=>{
    const url=new URL(req.url());
    if ((req.headers().authorization && url.origin!=='http://127.0.0.1:8000') ||
        url.hostname==='apihub.agnes-ai.com') unexpectedAuth.push(url.origin);
  };
  page.on('request',inspectNetwork);
  const username='test_'+randomUUID().replaceAll('-','').slice(0,16), password='FixturePass123!';
  await page.goto('http://127.0.0.1:5173/register');
  await page.getByPlaceholder('请输入用户名').fill(username);
  await page.getByPlaceholder('请输入密码',{exact:true}).fill(password);
  await page.getByPlaceholder('请再次输入密码').fill(password);
  await page.getByRole('button',{name:'注册',exact:true}).click();
  await expect(page).not.toHaveURL(/\/register/,{timeout:20000});
  await page.goto('http://127.0.0.1:5173/aichat');
  await page.getByPlaceholder('请输入问题...').fill('人工问题');
  const initial=page.waitForResponse(r=>r.request().method()==='POST' && r.url().endsWith('/stream'));
  await page.getByRole('button',{name:'发送'}).click();
  const stream=await initial;
  expect(stream.headers()['content-type']).toContain('text/event-stream');
  const frames=await stream.text();
  for (const event of ['start','status','delta','sources','done']) expect(frames).toContain(`event: ${event}\n`);
  await expect(page.getByText('人工测试回答 [E1]')).toBeVisible({timeout:20000});
  const token=await page.evaluate(()=>JSON.parse(localStorage.getItem('user')).token);
  const publicModels=await request.get('http://127.0.0.1:8000/api/v1/ai/models',{headers:{Authorization:token}});
  const modelsBody=JSON.stringify(await publicModels.json());
  for (const secretField of ['api_key','base_url','Agnes_API_KEY']) expect(modelsBody).not.toContain(secretField);
  const state=()=>request.get('http://127.0.0.1:8000/fixture/requests',{headers:{Authorization:token}}).then(r=>r.json());
  await expect.poll(async()=> (await state()).some(row=>row.status==='completed' && row.answer_version_id)).toBe(true);
  const initialConversation=await page.locator('select').inputValue();
  await page.getByRole('button',{name:'重新生成'}).click();
  await expect(page.getByText('人工重新生成答案')).toBeVisible({timeout:20000});
  const versions=await (await request.get(`http://127.0.0.1:8000/fixture/versions/${initialConversation}`,
    {headers:{Authorization:token}})).json();
  expect(versions.map(row=>row.version)).toEqual([1,2]);
  expect(versions[0].message_id).toBe(versions[1].message_id);
  expect(versions[0].id).not.toBe(versions[1].id);
  const duplicate=await page.evaluate(async conversation=>{
    const credential=JSON.parse(localStorage.getItem('user')).token;
    const key=crypto.randomUUID();
    const invoke=async()=>{
      const response=await fetch(`http://127.0.0.1:8000/api/v1/ai/conversations/${conversation}/stream`,{
        method:'POST',headers:{Authorization:credential,'Content-Type':'application/json','Idempotency-Key':key},
        body:JSON.stringify({question:'幂等合成问题'})});
      const body=await response.text();
      const terminal=body.split('\n\n').find(frame=>frame.startsWith('event: done\n'));
      const data=terminal?.split('\n').find(line=>line.startsWith('data: '));
      const value=data ? JSON.parse(data.slice(6)) : null;
      return {duplicate:value?.duplicate,id:value?.request_id || value?.request?.id};
    };
    return Promise.all([invoke(),invoke()]);
  },initialConversation);
  expect(duplicate.filter(item=>item.duplicate===false)).toHaveLength(1);
  expect(duplicate.filter(item=>item.duplicate===true)).toHaveLength(1);
  expect(duplicate[0].id).toBeTruthy();
  expect(duplicate[0].id).toBe(duplicate[1].id);
  const duplicateMessages=await page.evaluate(async conversation=>{
    const credential=JSON.parse(localStorage.getItem('user')).token;
    const response=await fetch(`http://127.0.0.1:8000/api/v1/ai/conversations/${conversation}`,
      {headers:{Authorization:credential}});
    return (await response.json()).messages.filter(item=>item.role==='user' && item.content==='幂等合成问题').length;
  },initialConversation);
  expect(duplicateMessages).toBe(1);
  await page.getByPlaceholder('请输入问题...').fill('故障测试');
  await page.getByRole('button',{name:'发送'}).click();
  await expect(page.getByText('服务暂时不可用，请稍后重试')).toBeVisible({timeout:20000});
  await expect.poll(async()=> (await state()).some(row=>row.status==='failed'),{timeout:15000}).toBe(true);
  await page.getByPlaceholder('请输入问题...').fill('取消测试');
  await page.getByRole('button',{name:'发送'}).click();
  await expect(page.getByText('人工测试增量')).toBeVisible({timeout:20000});
  await page.getByRole('button',{name:'停止'}).click();
  await expect.poll(async()=> (await state()).some(row=>row.status==='cancelled'),{timeout:15000}).toBe(true);
  const cancelled=(await state()).find(row=>row.status==='cancelled');
  const cancelledRead=await request.get(`http://127.0.0.1:8000/api/v1/ai/requests/${cancelled.id}`,
    {headers:{Authorization:token}});
  expect(cancelledRead.status()).toBe(200);
  const cancelledResult=await cancelledRead.json();
  expect(cancelledResult.partial_text).toBe('人工测试增量');
  expect(cancelledResult.partial_text_unverified).toBe(true);
  const conversationId=await page.locator('select').inputValue();
  await page.getByPlaceholder('请输入问题...').fill('恶意测试');
  await page.getByRole('button',{name:'发送'}).click();
  await expect(page.getByText('<img src=x onerror="window.s05FixtureXss=1">',{exact:true})).toBeVisible();
  await expect(page.locator('.plain-message img')).toHaveCount(0);
  await expect(page.getByRole('button',{name:'停止'})).toHaveCount(0,{timeout:20000});
  await page.reload();
  await page.locator('select').selectOption(conversationId);
  await expect(page.getByText('<img src=x onerror="window.s05FixtureXss=1">',{exact:true})).toBeVisible();
  expect(await page.evaluate(()=>window.s05FixtureXss)).toBeUndefined();

  const other=await browser.newContext();
  try {
    const second=await other.newPage();
    second.on('request',inspectNetwork);
    await second.goto('http://127.0.0.1:5173/register');
    await second.getByPlaceholder('请输入用户名').fill('other_'+randomUUID().replaceAll('-','').slice(0,16));
    await second.getByPlaceholder('请输入密码',{exact:true}).fill(password);
    await second.getByPlaceholder('请再次输入密码').fill(password);
    await second.getByRole('button',{name:'注册',exact:true}).click();
    await expect(second).not.toHaveURL(/\/register/,{timeout:20000});
    const result=await second.evaluate(async id=>{
      const credential=JSON.parse(localStorage.getItem('user')).token;
      const response=await fetch(`http://127.0.0.1:8000/api/v1/ai/conversations/${id}`,
        {headers:{Authorization:credential}});
      return response.status;
    },conversationId);
    expect(result).toBe(404);
    const requestStatus=await second.evaluate(async id=>{
      const credential=JSON.parse(localStorage.getItem('user')).token;
      return (await fetch(`http://127.0.0.1:8000/api/v1/ai/requests/${id}`,
        {headers:{Authorization:credential}})).status;
    },cancelled.id);
    expect(requestStatus).toBe(404);
    const limiter=await second.evaluate(async ()=>{
      const credential=JSON.parse(localStorage.getItem('user')).token;
      const headers={Authorization:credential,'Content-Type':'application/json'};
      const created=await fetch('http://127.0.0.1:8000/api/v1/ai/conversations',{
        method:'POST',headers,body:JSON.stringify({title:'限流验证',model_id:'agnes-flash'})});
      if (!created.ok) return {created:created.status};
      const conversation=(await created.json()).id;
      const results=[];
      for (let i=0;i<11;i++) {
        const response=await fetch(`http://127.0.0.1:8000/api/v1/ai/conversations/${conversation}/stream`,{
          method:'POST',headers:{...headers,'Idempotency-Key':crypto.randomUUID()},
          body:JSON.stringify({question:`限流合成问题${i}`})});
        const body=await response.text();
        const terminal=body.split('\n\n').find(frame=>frame.startsWith('event: done\n'));
        const data=terminal?.split('\n').find(line=>line.startsWith('data: '));
        const parsed=data ? JSON.parse(data.slice(6)) : null;
        results.push({status:response.status,done:parsed?.state?.status==='completed' && parsed?.result?.status==='complete',
                      limited:body.includes('"code":"rate_limited"')});
      }
      return {results};
    });
    expect(limiter.results).toHaveLength(11);
    expect(limiter.results.slice(0,10).every(item=>item.status===200 && item.done)).toBeTruthy();
    expect(limiter.results[10].limited).toBeTruthy();
  } finally { await other.close(); }
  expect(unexpectedAuth).toEqual([]);
  const serverLog=await readFile(new URL('../../../docs/s05/playwright-isolated-server.txt',import.meta.url),'utf8');
  for (const privateValue of [token,password,'人工问题','恶意测试']) {
    // Test only the boolean: never print credentials or the private text.
    expect(serverLog.includes(privateValue)).toBe(false);
  }
});
