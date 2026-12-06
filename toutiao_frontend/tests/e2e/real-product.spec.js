import { test, expect } from '@playwright/test';

async function verifiedStream(response, expectedNewsId = null) {
  expect(response.ok()).toBeTruthy();
  expect(response.headers()['content-type']).toContain('text/event-stream');
  const raw=await response.text();
  const events=raw.split(/\r?\n\r?\n/).filter(Boolean).map(frame=>{
    const lines=frame.split(/\r?\n/);
    const event=lines.find(line=>line.startsWith('event:'))?.slice(6).trim();
    const data=lines.filter(line=>line.startsWith('data:')).map(line=>line.slice(5).trimStart()).join('\n');
    return {event,data:JSON.parse(data)};
  });
  const diagnostic=events.map(item=>({event:item.event,status:item.data?.result?.status,
    reason:item.data?.result?.reason,code:item.data?.code}));
  expect(events.some(item=>item.event==='delta' && item.data.text),JSON.stringify(diagnostic)).toBeTruthy();
  expect(events.some(item=>item.event==='error')).toBeFalsy();
  const terminal=events.filter(item=>item.event==='done');
  expect(terminal).toHaveLength(1);
  const result=terminal[0].data.result;
  expect(['complete','partial']).toContain(result?.status);
  expect(result.answer).toBeTruthy();
  expect(result.citations?.length).toBeGreaterThan(0);
  if (expectedNewsId !== null) expect(result.citations.every(item=>item.news_id===expectedNewsId)).toBeTruthy();
  // Record only identifiers and aggregate status; never print questions or content.
  console.log(JSON.stringify({kind:'validated_stream',request_id:terminal[0].data.request_id,
    status:result.status,reference_status:result.reference_status,finish_reason:result.finish_reason,
    delta_count:events.filter(item=>item.event==='delta' && item.data.text).length,
    citation_news_ids:result.citations.map(item=>item.news_id),scope_news_id:expectedNewsId}));
  return result;
}

// Explicit opt-in only. All requests go to the real application; no mocks or routes.
// Credentials are supplied only through the test process environment.
test('real S05 product smoke', async ({page})=>{
  test.skip(process.env.S05_REAL_E2E !== '1','requires explicit real-service opt-in');
  const username=process.env.S05_E2E_USERNAME;
  const password=process.env.S05_E2E_PASSWORD;
  const question=process.env.S05_E2E_QUESTION;
  const followup=process.env.S05_E2E_FOLLOWUP;
  const newsId=process.env.S05_E2E_NEWS_ID;
  const frontend=process.env.S05_E2E_FRONTEND || 'http://127.0.0.1:5173';
  if (!username || !password || !question || !followup || !/^[1-9]\d*$/.test(newsId || '')) {
    throw new Error('Real smoke needs S05_E2E_USERNAME/PASSWORD/QUESTION/FOLLOWUP/NEWS_ID');
  }
  test.setTimeout(300000);
  await page.goto(`${frontend}/login`);
  await page.getByPlaceholder('请输入用户名').fill(username);
  await page.getByPlaceholder('请输入密码').fill(password);
  await page.getByRole('button',{name:'登录',exact:true}).click();
  await expect(page).not.toHaveURL(/\/login/,{timeout:30000});
  await page.goto(`${frontend}/aichat`);
  await page.getByPlaceholder('请输入问题...').fill(question);
  const firstResponse=page.waitForResponse(r=>r.request().method()==='POST' && /\/api\/v1\/ai\/conversations\/[^/]+\/stream$/.test(r.url()));
  await page.getByRole('button',{name:'发送'}).click();
  const first=await firstResponse;
  await verifiedStream(first);
  await expect(page.locator('.citation button').first()).toBeVisible({timeout:180000});
  const savedConversation=await page.locator('select').inputValue();
  expect(savedConversation).toBeTruthy();
  await page.locator('.citation button').first().click();
  await expect(page).toHaveURL(/\/news\/detail\/\d+/);
  await page.goBack();
  await expect(page).toHaveURL(/\/aichat/);
  await page.locator('select').selectOption(savedConversation);
  await expect(page.locator('.citation button').first()).toBeVisible();
  await page.getByPlaceholder('请输入问题...').fill(followup);
  const followResponse=page.waitForResponse(r=>r.request().method()==='POST' && /\/api\/v1\/ai\/conversations\/[^/]+\/stream$/.test(r.url()));
  await page.getByRole('button',{name:'发送'}).click();
  const follow=await verifiedStream(await followResponse);
  expect(follow.reference_status).toBe('resolved');
  await expect(page.getByRole('button',{name:'停止'})).toHaveCount(0,{timeout:180000});
  await page.locator('.citation button').first().click();
  await expect(page).toHaveURL(/\/news\/detail\/\d+/);
  const clickedNews=Number(new URL(page.url()).pathname.split('/').at(-1));
  expect(Number.isSafeInteger(clickedNews) && clickedNews>0).toBeTruthy();
  await page.getByRole('button',{name:'AI 解读这篇新闻'}).click();
  await expect(page).toHaveURL(/\/aichat\?news_id=\d+/);
  await expect(page.getByText(`新闻 #${clickedNews}`)).toBeVisible();
  await page.getByPlaceholder('请输入问题...').fill('这篇新闻主要报道了什么？请标注对应新闻引用。');
  const scoped=page.waitForResponse(r=>r.request().method()==='POST' && /\/api\/v1\/ai\/conversations\/[^/]+\/stream$/.test(r.url()));
  await page.getByRole('button',{name:'发送'}).click();
  const response=await scoped;
  expect(response.request().postDataJSON().news_id).toBe(clickedNews);
  await verifiedStream(response,clickedNews);
  await expect(page.getByRole('button',{name:'停止'})).toHaveCount(0,{timeout:180000});
});
