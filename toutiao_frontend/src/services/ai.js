import { apiConfig } from '../config/api.js';

function authExpired () {
  try { window.dispatchEvent(new CustomEvent('auth-expired')); } catch (e) { /* 非浏览器环境忽略 */ }
}

const BASE = `${apiConfig.baseURL}/api/v1/ai`;

export async function aiRequest(path, token, options = {}) {
  if (!token) throw new Error('请先登录');
  const response = await fetch(`${BASE}${path}`, {
    ...options,
    headers: { Authorization: token, 'Content-Type': 'application/json', ...options.headers },
  });
  if (!response.ok) {
    if (response.status === 401) { authExpired(); throw new Error('登录已过期，请重新登录'); }
    let detail = '';
    try { const payload = await response.json(); detail = payload && payload.detail ? String(payload.detail) : ''; } catch (e) { /* ignore */ }
    throw new Error(detail || `AI 服务请求失败（${response.status}）`);
  }
  return response.status === 204 ? null : response.json();
}

// TextDecoder handles multibyte characters split across arbitrary network chunks.
export async function consumeEvents(body, onEvent) {
  if (!body) throw new Error('浏览器不支持流式响应');
  const reader = body.getReader();
  const decoder = new TextDecoder('utf-8', { fatal: true });
  let buffer = '';
  let terminal = false;
  const dispatch = (block) => {
    let event = 'message';
    const data = [];
    for (const line of block.split(/\r\n|\r|\n/)) {
      if (!line || line.startsWith(':')) continue;
      const at = line.indexOf(':');
      const field = at < 0 ? line : line.slice(0, at);
      let value = at < 0 ? '' : line.slice(at + 1);
      if (value.startsWith(' ')) value = value.slice(1);
      if (field === 'event') event = value;
      if (field === 'data') data.push(value);
    }
    if (!data.length) return;
    if (terminal) throw new Error('收到终态后的多余事件');
    const payload = JSON.parse(data.join('\n'));
    if (event === 'done' || event === 'error') terminal = true;
    onEvent(event, payload);
  };
  try {
    while (true) {
      const { value, done } = await reader.read();
      buffer += decoder.decode(value, { stream: !done });
      buffer = buffer.replace(done ? /\r\n|\r/g : /\r\n|\r(?!$)/g, '\n');
      if (buffer.length > 1048576) throw new Error('流式数据过大');
      let boundary;
      while ((boundary = buffer.indexOf('\n\n')) !== -1) {
        const block = buffer.slice(0, boundary);
        buffer = buffer.slice(boundary + 2);
        dispatch(block);
      }
      if (done) break;
    }
    if (buffer.trim()) throw new Error('流式响应不完整');
    if (!terminal) throw new Error('流式响应未收到终态');
  } finally {
    await reader.cancel().catch(() => {});
    reader.releaseLock();
  }
}

export async function streamChat(conversationId, token, key, request, onEvent, signal, regenerate = false) {
  if (!token) throw new Error('请先登录');
  const suffix = regenerate ? 'regenerate/stream' : 'stream';
  const response = await fetch(`${BASE}/conversations/${encodeURIComponent(conversationId)}/${suffix}`, {
    method: 'POST', signal,
    headers: { Authorization: token, 'Content-Type': 'application/json', 'Idempotency-Key': key },
    ...(regenerate ? {} : { body: JSON.stringify(request) }),
  });
  if (!response.ok) {
    if (response.status === 401) { authExpired(); throw new Error('登录已过期，请重新登录'); }
    throw new Error(`AI 服务请求失败（${response.status}）`);
  }
  await consumeEvents(response.body, onEvent);
}

// 新闻详情原地解读：独立于聊天会话，仅绑定当前新闻
export async function streamNewsInterpret(newsId, token, key, onEvent, signal) {
  if (!token) throw new Error('请先登录');
  const response = await fetch(`${BASE}/news/${encodeURIComponent(newsId)}/interpret/stream`, {
    method: 'POST', signal,
    headers: { Authorization: token, 'Idempotency-Key': key },
  });
  if (!response.ok) {
    if (response.status === 401) { authExpired(); throw new Error('登录已过期，请重新登录'); }
    throw new Error(`解读服务请求失败（${response.status}）`);
  }
  await consumeEvents(response.body, onEvent);
}
