import { test, expect } from '@playwright/test';

test('partial answer has readable lists and no retry warning', async ({ page }) => {
  await page.addInitScript(() => localStorage.setItem('user-store', JSON.stringify({token:'fixture',isLogin:true})));
  await page.route('**/api/user/info', route => route.fulfill({ status: 200, contentType: 'application/json', body: JSON.stringify({code:200,data:{id:1,username:'fixture'}}) }));
  await page.route('**/api/v1/ai/**', async route => {
    const url = route.request().url();
    let response;
    if (url.endsWith('/models')) response = {models:[{id:'agnes-flash'}]};
    else if (url.endsWith('/conversations') && route.request().method() === 'POST') response = {id:'fixture'};
    else if (url.endsWith('/conversations')) response = {conversations:[]};
    else if (url.endsWith('/stream')) {
      const answer = '##能源新闻汇总\n\n1. 第一条：投资增长35% [E1]。 2. 第二条：项目已经投运 [E2]。 &gt; 注：当前证据仅覆盖部分新闻。';
      const event = `event: done\ndata: ${JSON.stringify({result:{status:'partial',answer,citations:[]}})}\n\n`;
      return route.fulfill({status:200,contentType:'text/event-stream',body:event});
    } else response = {};
    return route.fulfill({status:200,contentType:'application/json',body:JSON.stringify(response)});
  });
  await page.goto('http://127.0.0.1:5173/aichat');
  await page.getByPlaceholder('给新闻助手发送消息…').fill('能源新闻');
  await page.getByTitle('发送', {exact:true}).click();
  const body = page.locator('.pc-ai-body');
  await expect(body.locator('h2')).toHaveText('能源新闻汇总');
  await expect(body.locator('li')).toHaveCount(2);
  await expect(body.locator('blockquote')).toContainText('当前证据仅覆盖部分新闻');
  await expect(page.locator('.pc-notice')).toHaveCount(0);
  await expect(body.locator('.cite')).toHaveCount(2);
});

test('refresh control sits below suggestions and coverage guidance appears as a reply', async ({ page }) => {
  await page.addInitScript(() => localStorage.setItem('user-store', JSON.stringify({token:'fixture',isLogin:true})));
  await page.route('**/api/user/info', route => route.fulfill({status:200,contentType:'application/json',body:JSON.stringify({code:200,data:{id:1}})}));
  await page.route('**/api/v1/ai/**', route => {
    const url = route.request().url();
    if (url.endsWith('/stream')) {
      const result = {status:'out_of_coverage',retrieval:{time_source:'default_recent_seven_days',coverage:{end:'2025-09-22T02:30:00+00:00'}}};
      return route.fulfill({status:200,contentType:'text/event-stream',body:`event: done\ndata: ${JSON.stringify({result})}\n\n`});
    }
    const response = url.endsWith('/models') ? {models:[{id:'agnes-flash'}]} :
      url.endsWith('/conversations') && route.request().method() === 'POST' ? {id:'fixture'} : {conversations:[]};
    return route.fulfill({status:200,contentType:'application/json',body:JSON.stringify(response)});
  });
  await page.goto('http://127.0.0.1:5173/aichat');
  const refresh = page.getByRole('button', {name:'换一换推荐问题'});
  const suggestions = page.locator('.pc-examples');
  await expect(refresh.locator('svg')).toBeVisible();
  expect((await refresh.boundingBox()).y).toBeGreaterThan((await suggestions.boundingBox()).y + (await suggestions.boundingBox()).height - 1);
  await refresh.click();
  await page.getByPlaceholder('给新闻助手发送消息…').fill('最近的科技新闻');
  await page.getByTitle('发送', {exact:true}).click();
  await expect(page.locator('.pc-ai-body')).toContainText('新闻库没有覆盖所询问的时间');
  await expect(page.locator('.pc-ai-body')).toContainText('2025/9/22');
  await expect(page.locator('.pc-notice')).toHaveCount(0);
  await expect(page.getByTitle('重新生成')).toHaveCount(0);
});

test('long category catalogue renders readable titles and ordered references', async ({page}) => {
  await page.addInitScript(() => localStorage.setItem('user-store', JSON.stringify({token:'fixture',isLogin:true})));
  await page.route('**/api/user/info', route => route.fulfill({status:200,contentType:'application/json',body:JSON.stringify({code:200,data:{id:1}})}));
  await page.route('**/api/v1/ai/**', route => {
    const url=route.request().url();
    if (url.endsWith('/stream')) {
      const answer='### 科技新闻\n\n共 50 条。\n\n'+Array.from({length:50},(_,i)=>`${i+1}. **新闻标题${i+1}**：新闻摘要。 [E${i+1}]`).join('\n\n');
      const citations=Array.from({length:50},(_,i)=>({label:`E${i+1}`,title:`新闻标题${i+1}`,news_id:i+1}));
      return route.fulfill({status:200,contentType:'text/event-stream',body:`event: done\ndata: ${JSON.stringify({result:{status:'complete',answer,citations}})}\n\n`});
    }
    const data=url.endsWith('/models')?{models:[{id:'test'}]}:url.endsWith('/conversations')&&route.request().method()==='POST'?{id:'fixture'}:{conversations:[]};
    return route.fulfill({status:200,contentType:'application/json',body:JSON.stringify(data)});
  });
  await page.goto('http://127.0.0.1:5173/aichat');
  await page.getByPlaceholder('给新闻助手发送消息…').fill('整理科技新闻');
  await page.getByTitle('发送',{exact:true}).click();
  const body=page.locator('.pc-ai-body');
  await expect(body.locator('h3')).toHaveText('科技新闻');
  await expect(body.locator('li')).toHaveCount(50);
  await expect(body.locator('.cite')).toHaveCount(50);
  await page.getByRole('button',{name:/参考来源 50/}).click();
  await expect(page.locator('.pc-source')).toHaveCount(50);
  await expect(page.locator('.pc-source-index').nth(1)).toHaveText('E2');
});
