<template>
  <div class="pc-root">
    <!-- 移动端抽屉遮罩 -->
    <div v-if="drawerOpen" class="pc-drawer-mask" @click="drawerOpen=false"></div>

    <aside class="pc-sidebar" :class="{collapsed: sidebarCollapsed, 'mobile-open': drawerOpen}">
      <div class="pc-sidebar-head">
        <div class="pc-brand">
          <span class="pc-brand-mark">AI</span>
          <span v-if="!sidebarCollapsed" class="pc-brand-name">新闻助手</span>
        </div>
        <button class="pc-icon-btn" :title="sidebarCollapsed ? '展开侧栏' : '收起侧栏'" @click="toggleSidebar">
          <svg viewBox="0 0 24 24" width="18" height="18"><path d="M4 6h16M4 12h16M4 18h16" stroke="currentColor" stroke-width="1.6" fill="none" stroke-linecap="round"/></svg>
        </button>
      </div>

      <button class="pc-new-chat" @click="newChat">
        <svg viewBox="0 0 24 24" width="18" height="18"><path d="M12 5v14M5 12h14" stroke="currentColor" stroke-width="1.8" fill="none" stroke-linecap="round"/></svg>
        <span v-if="!sidebarCollapsed">新建会话</span>
      </button>

      <div v-if="!sidebarCollapsed" class="pc-session-list">
        <template v-for="group in sessionGroups" :key="group.name">
          <div class="pc-group-title">{{ group.name }}</div>
          <div v-for="session in group.items" :key="session.id"
               class="pc-session" :class="{active: session.id===conversationId}"
               @click="selectSession(session.id)">
            <span class="pc-session-title">{{ session.title }}</span>
            <button class="pc-more" title="更多" @click.stop="openMenu(session.id)">
              <svg viewBox="0 0 24 24" width="16" height="16"><circle cx="5" cy="12" r="1.7" fill="currentColor"/><circle cx="12" cy="12" r="1.7" fill="currentColor"/><circle cx="19" cy="12" r="1.7" fill="currentColor"/></svg>
            </button>
            <div v-if="menuSession===session.id" class="pc-menu" @click.stop>
              <button @click="renameSession(session)">重命名</button>
              <button class="danger" @click="deleteSession(session)">删除</button>
            </div>
          </div>
        </template>
        <div v-if="!conversations.length" class="pc-session-empty">暂无历史会话</div>
      </div>

      <button v-if="!sidebarCollapsed" class="pc-clear-history" @click="clearHistory">清空历史记录</button>
      <div v-if="!sidebarCollapsed" class="pc-sidebar-foot">
        <div class="pc-user-dot"></div>
        <span>我的账户</span>
      </div>
    </aside>

    <main class="pc-main">
      <header class="pc-topbar">
        <button class="pc-icon-btn" title="历史会话" @click="drawerOpen=true">
          <svg viewBox="0 0 24 24" width="20" height="20"><path d="M4 6h16M4 12h16M4 18h16" stroke="currentColor" stroke-width="1.6" fill="none" stroke-linecap="round"/></svg>
        </button>
        <div class="pc-topbar-title">{{ activeSession ? activeSession.title : '新对话' }}</div>
        <label v-if="!conversationId && models.length" class="pc-model-label">
          <span class="sr-only">新会话模型</span>
          <select v-model="selectedModelId" aria-label="新会话模型" :disabled="generating">
            <option v-for="model in models" :key="model.id" :value="model.id">{{ model.label }}{{ model.agent_supported ? '' : '（不支持 Agent 工具）' }}</option>
          </select>
        </label>
        <button class="pc-icon-btn pc-new-btn" title="新建会话" @click="newChat">
          <svg viewBox="0 0 24 24" width="20" height="20"><path d="M12 5v14M5 12h14" stroke="currentColor" stroke-width="1.8" fill="none" stroke-linecap="round"/></svg>
        </button>
      </header>

      <div class="pc-scroll" ref="scrollEl" @scroll="onScroll">
        <div class="pc-center">
          <div v-if="!messages.length" class="pc-welcome">
            <div class="pc-welcome-mark">AI</div>
            <h1>有什么新闻想了解？</h1>
            <p>可以直接提问，也可以从下面的话题开始。</p>
            <div class="pc-example-head">试试这样问</div>
            <div class="pc-examples">
              <button v-for="example in examples" :key="example" class="pc-example" @click="fillExample(example)">
                {{ example }}
              </button>
            </div>
            <button class="pc-refresh" @click="refreshExamples" aria-label="换一换推荐问题">
              <svg viewBox="0 0 24 24" width="15" height="15" aria-hidden="true"><path d="M20 11a8 8 0 1 0-2.3 5.7M20 5v6h-6" stroke="currentColor" stroke-width="1.8" fill="none" stroke-linecap="round" stroke-linejoin="round"/></svg>
              换一换
            </button>
          </div>

          <div v-else class="pc-messages">
            <div v-for="(message, index) in messages" :key="message.id || index"
                 :class="['pc-msg', message.role==='user' ? 'is-user' : 'is-ai']">
              <template v-if="message.role==='user'">
                <div class="pc-user-bubble">{{ message.content }}</div>
              </template>
              <template v-else>
                <div v-if="message.tools && message.tools.length" class="pc-trace">
                  <button class="pc-trace-head" @click="message.toolsOpen=!message.toolsOpen">
                    <span class="pc-agent-dot" :class="{busy: message.streaming}"></span>
                    <span v-if="message.streaming">正在分析 · {{ runningLabel(message) }}</span>
                    <span v-else>分析过程 · {{ message.tools.length }} 步</span>
                    <svg viewBox="0 0 24 24" width="13" height="13" :style="{transform: message.toolsOpen?'rotate(180deg)':'none'}"><path d="M6 9l6 6 6-6" stroke="currentColor" stroke-width="1.8" fill="none" stroke-linecap="round"/></svg>
                  </button>
                  <div v-if="message.toolsOpen" class="pc-trace-steps">
                    <div v-for="(tool, ti) in message.tools" :key="ti" class="pc-trace-step" :class="tool.status">
                      <div class="pc-step-line">
                        <span class="pc-step-icon">
                          <svg v-if="tool.status==='running'" class="spin" viewBox="0 0 24 24" width="13" height="13"><circle cx="12" cy="12" r="8" stroke="currentColor" stroke-width="2.4" fill="none" stroke-dasharray="38 14" stroke-linecap="round"/></svg>
                          <svg v-else-if="tool.status==='error' || tool.status==='insufficient'" viewBox="0 0 24 24" width="13" height="13"><path d="M6 6l12 12M18 6L6 18" stroke="currentColor" stroke-width="2" fill="none" stroke-linecap="round"/></svg>
                          <svg v-else viewBox="0 0 24 24" width="13" height="13"><path d="M5 12l4 4L19 6" stroke="currentColor" stroke-width="2" fill="none" stroke-linecap="round" stroke-linejoin="round"/></svg>
                        </span>
                        <span class="pc-step-label">{{ tool.label }}</span>
                        <button v-if="tool.detailFull && tool.detailFull !== (tool.summary || tool.detail)" class="pc-step-toggle" @click="tool.expanded=!tool.expanded">{{ tool.expanded ? '收起' : '详情' }}</button>
                      </div>
                      <div v-if="tool.summary || tool.detail" class="pc-step-summary">{{ tool.summary || tool.detail }}</div>
                      <div v-if="tool.expanded && tool.detailFull" class="pc-step-full">{{ tool.detailFull }}</div>
                    </div>
                  </div>
                </div>

                <div class="pc-ai-body markdown-body" v-html="renderMarkdown(message.content, message.streaming)"></div>
                <div v-if="message.streaming" class="pc-typing"><span></span><span></span><span></span></div>
                <div v-if="message.notice" class="pc-notice">{{ message.notice }}<button v-if="!message.streaming" @click="retryMessage(message)">重试</button></div>

                <div v-if="message.sources && message.sources.length" class="pc-sources">
                  <button class="pc-sources-head" @click="message.sourcesOpen=!message.sourcesOpen">
                    <svg viewBox="0 0 24 24" width="15" height="15"><path d="M4 5h16v14H4z" stroke="currentColor" stroke-width="1.5" fill="none"/><path d="M8 9h8M8 13h5" stroke="currentColor" stroke-width="1.5" stroke-linecap="round"/></svg>
                    参考来源 {{ message.sources.length }}
                    <svg viewBox="0 0 24 24" width="13" height="13" :style="{transform: message.sourcesOpen?'rotate(180deg)':'none'}"><path d="M6 9l6 6 6-6" stroke="currentColor" stroke-width="1.8" fill="none" stroke-linecap="round"/></svg>
                  </button>
                  <div v-if="message.sourcesOpen" class="pc-source-list">
                    <a v-for="source in message.sources" :key="source.label" class="pc-source" :href="'/news/detail/'+source.newsId" target="_blank" rel="noopener">
                      <span class="pc-source-index">{{ source.label }}</span>
                      <span class="pc-source-title">{{ source.title }}</span>
                      <span class="pc-source-date">{{ source.date }}</span>
                    </a>
                  </div>
                </div>
                <div v-if="!message.streaming && message.content" class="pc-actions">
                  <button title="复制" @click="copyMessage(message)">
                    <svg viewBox="0 0 24 24" width="16" height="16"><rect x="9" y="9" width="10" height="10" rx="2" stroke="currentColor" stroke-width="1.6" fill="none"/><path d="M15 9V6a2 2 0 0 0-2-2H6a2 2 0 0 0-2 2v7a2 2 0 0 0 2 2h3" stroke="currentColor" stroke-width="1.6" fill="none"/></svg>
                  </button>
                  <button v-if="message.canRegenerate !== false" title="重新生成" @click="regenerate(message)">
                    <svg viewBox="0 0 24 24" width="16" height="16"><path d="M20 11a8 8 0 1 0-2.3 5.7M20 5v6h-6" stroke="currentColor" stroke-width="1.6" fill="none" stroke-linecap="round" stroke-linejoin="round"/></svg>
                  </button>
                </div>

              </template>
            </div>
          </div>
        </div>
      </div>

      <button v-if="!autoFollow && messages.length" class="pc-scroll-bottom" title="回到底部" @click="jumpToBottom">
        <svg viewBox="0 0 24 24" width="18" height="18"><path d="M6 9l6 6 6-6" stroke="currentColor" stroke-width="2" fill="none" stroke-linecap="round"/></svg>
      </button>
      <div class="pc-composer-wrap">
        <div class="pc-composer">
          <textarea ref="inputEl" v-model="input" rows="1" placeholder="给新闻助手发送消息…"
                    @keydown.enter.exact.prevent="send" @input="autoGrow"></textarea>
          <button v-if="generating" class="pc-send stop" title="停止生成" @click="stopGeneration">
            <svg viewBox="0 0 24 24" width="18" height="18"><rect x="7" y="7" width="10" height="10" rx="2" fill="currentColor"/></svg>
          </button>
          <button v-else class="pc-send" :disabled="!input.trim()" title="发送" @click="send">
            <svg viewBox="0 0 24 24" width="18" height="18"><path d="M12 19V5M6 11l6-6 6 6" stroke="currentColor" stroke-width="2" fill="none" stroke-linecap="round" stroke-linejoin="round"/></svg>
          </button>
        </div>
        <div class="pc-disclaimer">AI 生成内容仅供参考，请以原文为准</div>
      </div>
    </main>
    <tab-bar />
  </div>
</template>

<script setup>
import { computed, nextTick, onBeforeUnmount, onMounted, reactive, ref, watch } from 'vue';
import { useRoute, useRouter } from 'vue-router';
import { showToast, showConfirmDialog } from 'vant';
import { marked } from 'marked';
import DOMPurify from 'dompurify';
import TabBar from '../components/TabBar.vue';
import { aiRequest, streamChat } from '../services/ai.js';
import { pickRecommendations } from '../data/recommendations.js';
import { formatAnswerMarkdown } from '../services/answer-format.js';
import { useUserStore } from '../store/user';

const route = useRoute(), router = useRouter(), user = useUserStore();
const sidebarCollapsed = ref(false);
const drawerOpen = ref(false);
const input = ref('');
const inputEl = ref(null);
const scrollEl = ref(null);
const generating = ref(false);
const autoFollow = ref(true);
const isMobile = ref(window.innerWidth < 760);
const onResize = () => { isMobile.value = window.innerWidth < 760; };
window.addEventListener('resize', onResize);

const conversations = ref([]);
const conversationId = ref('');
const models = ref([]);
const selectedModelId = ref('');
const messages = ref([]);
const menuSession = ref('');
const examples = ref(pickRecommendations(3));
const contextNewsId = computed(() => {
  const raw = String(route.query.news_id || '');
  const value = Number(raw);
  return /^[1-9]\d*$/.test(raw) && Number.isSafeInteger(value) ? value : null;
});
const activeSession = computed(() => conversations.value.find(s => s.id === conversationId.value) || null);
const sessionGroups = computed(() => {
  const today = new Date().toDateString();
  const groups = [];
  for (const item of conversations.value) {
    const date = item.created_at ? new Date(item.created_at) : null;
    const name = date && date.toDateString() === today ? '今天' : '更早';
    let group = groups.find(g => g.name === name);
    if (!group) { group = { name, items: [] }; groups.push(group); }
    group.items.push(item);
  }
  return groups;
});
const token = () => user.token;
const errorMessages = {
  rate_limited: '请求过于频繁，请稍后重试',
  user_busy: '已有请求正在处理，请稍后重试',
  global_busy: '当前服务繁忙，请稍后重试',
  service_error: '服务暂时不可用，请稍后重试',
  timeout: '请求超时，请稍后重试',
  outcome_unknown: '服务端结果待确认，请刷新会话',
  request_conflict: '请求标识冲突，请重新发起',
  not_found: '会话或请求不存在',
  authentication: '模型服务鉴权异常，请联系管理员',
  provider_error: '模型服务暂时不可用，请稍后重试',
};
const toolLabels = { analysis: '分析问题', plan: '规划任务', retrieval: '检索新闻并整理证据', answer: '生成回答', search_news: '检索相关新闻', news_detail: '读取新闻原文', news_stats: '统计新闻数据' };
function toolLabel(tool) { return toolLabels[tool] || '处理'; }
function renderMarkdown(text, streaming) {
  let value = formatAnswerMarkdown(text);
  value = value.replace(/\[E(\d+)\]/g, '<sup class="cite">$1</sup>');
  if (streaming) {
    const fences = (value.match(/```/g) || []).length;
    if (fences % 2 === 1) value += '\n```';
  }
  try {
    return DOMPurify.sanitize(marked.parse(value, { gfm: true, breaks: true }), { USE_PROFILES: { html: true } });
  } catch (e) { return ''; }
}
const FOLLOW_THRESHOLD = 80;
let scrollFrame = null;
function onScroll() {
  const el = scrollEl.value;
  if (!el) return;
  const distance = el.scrollHeight - el.scrollTop - el.clientHeight;
  autoFollow.value = distance <= FOLLOW_THRESHOLD;
  if (autoFollow.value) {
    const button = document.querySelector('.pc-scroll-bottom');
    if (button) button.blur();
  }
}
function scheduleScroll(force = false) {
  if (force) autoFollow.value = true;
  if (!autoFollow.value || scrollFrame !== null) return;
  scrollFrame = requestAnimationFrame(() => {
    scrollFrame = null;
    const el = scrollEl.value;
    if (el && autoFollow.value) el.scrollTop = el.scrollHeight;
  });
}
function scrollToBottom(force = false) { scheduleScroll(force); }
function jumpToBottom() { autoFollow.value = true; scrollToBottom(true); }
function autoGrow() {
  const el = inputEl.value; if (!el) return;
  el.style.height = 'auto'; el.style.height = Math.min(el.scrollHeight, 180) + 'px';
}
function newChat() {
  stop();
  conversationId.value = ''; messages.value = []; input.value = ''; drawerOpen.value = false; autoFollow.value = true;
  examples.value = pickRecommendations(3);
  nextTick(() => inputEl.value && inputEl.value.focus());
}
async function refreshConversations() {
  if (!token()) return;
  try {
    const data = await aiRequest('/conversations', token());
    conversations.value = data.conversations || [];
  } catch (error) { if (error.name !== 'AbortError') showToast(error.message); }
}
async function loadHistory(id) {
  if (!id || !token()) { messages.value = []; return; }
  try {
    const data = await aiRequest(`/conversations/${encodeURIComponent(id)}`, token());
    messages.value = (data.messages || []).map(item => ({
      id: item.id, role: item.role, content: item.content,
      citations: item.citations || [], sources: (item.citations || []).map(c => ({ label: c.label, title: c.title, newsId: c.news_id, date: (c.publish_time || '').slice(0, 10) })),
      streaming: false, sourcesOpen: false,
      tools: (item.trace || []).map(t => ({ tool: t.tool, label: toolLabel(t.tool), status: traceStatus(t.status), summary: t.summary || '', detailFull: t.summary || '', expanded: false })),
      toolsOpen: false,
    }));
    nextTick(() => scrollToBottom(true));
  } catch (error) { showToast(error.message); }
}
function selectSession(id) { conversationId.value = id; drawerOpen.value = false; menuSession.value = ''; loadHistory(id); }
function openMenu(id) { menuSession.value = menuSession.value === id ? '' : id; }
async function renameSession(session) {
  const title = window.prompt('重命名会话', session.title);
  if (!title || !title.trim()) return;
  try {
    await aiRequest(`/conversations/${encodeURIComponent(session.id)}`, token(), { method: 'PATCH', body: JSON.stringify({ title: title.trim() }) });
    session.title = title.trim(); menuSession.value = '';
  } catch (error) { showToast(error.message); }
}
async function clearHistory() {
  if (generating.value) { showToast('请先停止当前生成，再清空历史'); return; }
  try {
    await showConfirmDialog({
      title: '清空历史记录',
      message: '将删除当前账户的全部 AI 问答会话、消息、回答版本和引用快照，且不可恢复。新闻原文、收藏、浏览历史及其他用户数据不受影响。',
      confirmButtonText: '确认清空',
      cancelButtonText: '取消',
    });
    const result = await aiRequest('/conversations', token(), { method: 'DELETE' });
    conversations.value = []; conversationId.value = ''; messages.value = [];
    examples.value = pickRecommendations(3);
    showToast(`已清空 ${result?.deleted ?? 0} 个会话`);
  } catch (error) {
    if (error !== 'cancel') showToast(error.message || '清空历史失败');
  }
}
async function deleteSession(session) {
  try {
    await showConfirmDialog({ title: '删除会话', message: '删除后将无法恢复，确定删除？' });
    await aiRequest(`/conversations/${encodeURIComponent(session.id)}`, token(), { method: 'DELETE' });
    conversations.value = conversations.value.filter(item => item.id !== session.id);
    if (conversationId.value === session.id) { conversationId.value = ''; messages.value = []; }
  } catch (error) { if (error !== 'cancel') showToast(error.message || '删除失败'); }
  menuSession.value = '';
}
function refreshExamples() {
  examples.value = pickRecommendations(3, examples.value);
}
function fillExample(example) { input.value = example; nextTick(() => { autoGrow(); inputEl.value && inputEl.value.focus(); }); }

let controller = null;
function stop() {
  controller?.abort();
  controller = null;
  generating.value = false;
  const last = messages.value[messages.value.length - 1];
  if (last && last.role === 'assistant' && last.streaming) {
    last.streaming = false;
    (last.tools || []).forEach(t => { if (t.status === 'running') t.status = 'cancelled'; });
    last.notice = last.content ? '已停止生成，已保留已生成内容' : '已停止生成';
  }
}
async function loadModels() {
  const data = await aiRequest('/models', token());
  models.value = data.models || [];
  if (!models.value.some(model => model.id === selectedModelId.value)) {
    selectedModelId.value = data.default_model && models.value.some(model => model.id === data.default_model)
      ? data.default_model : (models.value[0]?.id || '');
  }
}
async function ensureConversation() {
  if (conversationId.value) return conversationId.value;
  await loadModels();
  if (!selectedModelId.value) throw new Error('当前没有可用模型');
  const created = await aiRequest('/conversations', token(), { method: 'POST',
    body: JSON.stringify({ title: '新会话', model_id: selectedModelId.value }) });
  conversationId.value = created.id;
  await refreshConversations();
  return created.id;
}
async function run(question, regenerate = false, reuseUser = false) {
  if (generating.value) return;
  if (!token()) { showToast('请先登录'); router.push('/login'); return; }
  const generation = { id: undefined };
  const abortController = new AbortController();
  controller = abortController;
  generating.value = true;
  let current;
  try {
    if (!regenerate && !reuseUser) messages.value.push({ id: undefined, role: 'user', content: question });
    current = reactive({ role: 'assistant', content: '', citations: [], sources: [], streaming: true, sourcesOpen: false,
      tools: [{ tool: 'analysis', label: '分析问题', status: 'running', summary: '', detailFull: '', expanded: false }], toolsOpen: true });
    messages.value.push(current);
    nextTick(() => scrollToBottom(true));
    const id = await ensureConversation();
    await streamChat(id, token(), crypto.randomUUID(),
      { question, news_id: contextNewsId.value, mode: 'auto' }, (event, data) => {
        if (event === 'delta') {
          current.content += data.text || '';
          markStep(current, 'retrieval', 'done');
          if (!current.tools.some(t => t.tool === 'answer')) current.tools.push({ tool: 'answer', label: '生成回答', status: 'running', detail: '' });
          nextTick(() => scheduleScroll());
          maybeRefreshTitle();
        }
        if (event === 'status' && data.state === 'generating') {
          if (!current.tools.some(t => t.tool === 'retrieval' || t.tool === 'news_stats')) {
            current.tools.push({ tool: 'retrieval', label: '检索新闻并整理证据', status: 'running', detail: '' });
          }
          maybeRefreshTitle();
        }
        if (event === 'route') {
          markStep(current, 'analysis', 'done');
          if (data.route === 'agent') {
            markStep(current, 'retrieval', 'done');
            if (!current.tools.some(t => t.tool === 'plan')) current.tools.push({ tool: 'plan', label: '规划任务', status: 'done', detail: '' });
          } else if (data.route === 'stats') {
            markStep(current, 'retrieval', 'done');
            if (!current.tools.some(t => t.tool === 'news_stats')) current.tools.push({ tool: 'news_stats', label: '查询统计数据', status: 'running', detail: '' });
          } else {
            const item = current.tools.find(t => t.tool === 'retrieval');
            if (!item) current.tools.push({ tool: 'retrieval', label: '检索新闻并整理证据', status: 'running', detail: '' });
          }
          maybeRefreshTitle();
        }
        if (event === 'tool_start') {
          markStep(current, 'retrieval', 'done');
          current.tools.push({ tool: data.tool, label: toolLabel(data.tool), status: 'running', summary: '', detailFull: '', expanded: false });
          current.toolsOpen = true;
          nextTick(() => scheduleScroll());
        }
        if (event === 'tool_result') {
          const target = [...current.tools].reverse().find(t => t.tool === data.tool && t.status === 'running');
          if (target) { target.status = data.status === 'ok' ? 'done' : 'error'; target.summary = data.summary || ''; target.detailFull = data.detail || ''; target.expanded = false; }
        }
        if (event === 'tool_end') { current.toolsOpen = false; }
        if (event === 'error') {
          current.streaming = false;
          current.tools.forEach(t => { if (t.status === 'running') t.status = 'error'; });
          current.notice = errorMessages[data.code] || '请求未完成，请稍后重试';
        }
        if (event === 'done') {
          current.streaming = false;
          current.tools.forEach(t => { if (t.status === 'running') t.status = 'done'; });
          if (data.duplicate) { current.notice = '请求已存在，请刷新会话查看结果'; return; }
          const result = data.result || {};
          if (result.citations && result.citations.length) {
            const retrieval = current.tools.find(t => t.tool === 'retrieval');
            if (retrieval) retrieval.summary = `引用 ${result.citations.length} 条`;
          }
          current.toolsOpen = false;
          if (result.status === 'complete' || result.status === 'partial') {
            current.content = result.answer || current.content;
            current.citations = result.citations || [];
            current.sources = (result.citations || []).map(c => ({ label: c.label, title: c.title, newsId: c.news_id, date: (c.publish_time || '').slice(0, 10) }));
            if (result.tool_trace && result.tool_trace.length) {
              current.tools = result.tool_trace.map(t => ({ tool: t.tool, label: toolLabel(t.tool), status: traceStatus(t.status), summary: t.summary || '', detailFull: t.summary || '', expanded: false }));
            }
            if (result.status === 'partial' && (result.error || result.error_code)) {
              current.notice = '回答生成中断，已保留已收到的部分内容。';
            }
          } else if (['out_of_coverage', 'clarification_required', 'no_evidence', 'insufficient'].includes(result.status)) {
            current.content = result.answer || statusNotice(result.status, '', result.retrieval || result);
            current.canRegenerate = false;
          } else {
            if (result.answer) current.content = result.answer;
            current.notice = statusNotice(result.status, result.error || result.error_code, result.retrieval || result);
          }
        }
      }, abortController.signal, regenerate);
  } catch (error) {
    if (current) {
      current.streaming = false;
      if (error.name === 'AbortError') {
        current.tools.forEach(t => { if (t.status === 'running') t.status = 'cancelled'; });
        current.notice = '已停止接收，服务端状态待确认';
      } else { current.notice = error.message || '请求中断'; }
    }
  } finally {
    controller = null; generating.value = false;
    if (current && !current.streaming) { await refreshConversations(); }
  }
}
function traceStatus(status) {
  if (status === 'ok') return 'done';
  if (status === 'duplicate' || status === 'skipped') return 'skipped';
  return 'error';
}
function statusNotice(status, code = '', details = {}) {
  if (status === 'out_of_coverage') {
    const end = details.coverage?.end;
    const latest = end ? new Date(end).toLocaleDateString('zh-CN', { timeZone: 'Asia/Shanghai' }) : '';
    const period = details.time_source === 'default_recent_seven_days' ? '“最近”按近 7 个自然日计算。' : '';
    return `${period}新闻库没有覆盖所询问的时间${latest ? `，现有数据最晚到 ${latest}` : ''}。可尝试查询历史新闻。`;
  }
  if (status === 'clarification_required') {
    const reason = details.reason;
    if (reason === 'current_news_required') return '请先选择一篇新闻，再询问这篇新闻的内容。';
    if (reason === 'unresolved_reference') return '无法确定你指的是哪条新闻或哪个对象，请补充名称。';
    return '请补充具体时间范围后再试，例如“2025年9月发布的新闻”。';
  }
  return ({
    no_evidence: '没有找到符合条件的新闻，请换个范围或问法。',
    insufficient: '没有找到足够的依据，请补充更具体的问题或换个问法。',
    service_error: '生成服务暂时不可用，请稍后重试。',
    budget_exhausted: '本次分析预算已用完，请稍后重试。',
    partial: '部分问题缺少证据，已保留有依据的内容。',
    timeout: '生成超时，请稍后重试。',
    cancelled: '已停止生成。',
  })[code || status] || ({
    rate_limit: '请求过于频繁，请稍后重试。',
    unavailable: '网络或模型服务暂时不可用，请稍后重试。',
    timeout: '生成超时，请稍后重试。',
    authentication: '模型服务鉴权异常，请联系管理员。',
    invalid_response: '模型返回格式异常，请重试。',
    provider_error: '模型服务暂时不可用，请稍后重试。',
  }[code]) || '生成未完成，请稍后重试。';
}
function runningLabel(message) {
  const running = (message.tools || []).find(t => t.status === 'running');
  return running ? running.label : '正在生成回答';
}
function markStep(message, tool, status) {
  const item = message.tools.find(t => t.tool === tool);
  if (item) item.status = status;
}
let titleRefreshTimer = null;
function maybeRefreshTitle() {
  if (titleRefreshTimer) return;
  titleRefreshTimer = setTimeout(() => { titleRefreshTimer = null; refreshConversations(); }, 500);
}
async function send() {
  const question = input.value.trim();
  if (!question || generating.value) return;
  input.value = ''; autoGrow(); autoFollow.value = true;
  await run(question);
}
async function regenerate(message) {
  const index = messages.value.indexOf(message);
  if (index < 0 || generating.value) return;
  const previous = messages.value[index - 1];
  if (!previous || previous.role !== 'user' || !conversationId.value) return;
  messages.value.splice(index, 1);
  await run(previous.content, true);
}
async function retryMessage(message) {
  const index = messages.value.indexOf(message);
  const previous = messages.value[index - 1];
  if (index < 0 || !previous || previous.role !== 'user' || generating.value) return;
  messages.value.splice(index, 1);
  await run(previous.content, false, true);
}
async function copyMessage(message) {
  try { await navigator.clipboard.writeText(message.content); showToast('已复制'); } catch (e) { showToast('复制失败'); }
}
watch(() => user.token, () => {
  conversations.value = []; conversationId.value = ''; messages.value = []; stop();
  if (token()) { refreshConversations(); }
});
onMounted(async () => {
  await refreshConversations();
  if (token()) { try { await loadModels(); } catch (_) { /* Retry on first send. */ } }
});
onBeforeUnmount(() => { window.removeEventListener('resize', onResize); stop(); });
</script>

<style scoped>
.pc-root{display:flex;height:100vh;background:#fff;color:#1f2328;font-family:-apple-system,BlinkMacSystemFont,"Segoe UI",Helvetica,Arial,sans-serif}
.pc-sidebar{position:fixed;left:0;top:0;bottom:0;z-index:30;width:280px;background:#f7f7f8;border-right:1px solid #ececee;display:flex;flex-direction:column;padding:12px;box-sizing:border-box;transform:translateX(-100%);transition:transform .2s ease}
.pc-sidebar.mobile-open{transform:translateX(0)}
.pc-sidebar-head{display:flex;align-items:center;justify-content:space-between;padding:4px 4px 12px}
.pc-brand{display:flex;align-items:center;gap:8px}
.pc-brand-mark{width:28px;height:28px;border-radius:8px;background:#1f2328;color:#fff;font-size:12px;display:flex;align-items:center;justify-content:center;font-weight:600}
.pc-brand-name{font-size:14px;font-weight:600}
.pc-icon-btn{border:none;background:transparent;color:#6b7280;width:32px;height:32px;border-radius:8px;display:flex;align-items:center;justify-content:center;cursor:pointer}
.pc-icon-btn:hover{background:#ececee}
.pc-new-chat{display:flex;align-items:center;gap:8px;border:1px solid #e3e4e6;background:#fff;border-radius:10px;padding:9px 10px;font-size:13px;color:#1f2328;cursor:pointer;margin:4px 0 14px}
.pc-new-chat:hover{border-color:#c9d3dd}
.pc-session-list{flex:1;overflow-y:auto;min-height:0}
.pc-group-title{font-size:11px;color:#9aa0a6;padding:10px 8px 4px}
.pc-session{position:relative;display:flex;align-items:center;gap:6px;padding:8px 8px;border-radius:8px;cursor:pointer;font-size:13px;color:#3c4043}
.pc-session:hover{background:#ececee}
.pc-session.active{background:#e8eaed;color:#1f2328}
.pc-session-title{flex:1;overflow:hidden;text-overflow:ellipsis;white-space:nowrap}
.pc-more{border:none;background:transparent;color:#9aa0a6;opacity:0;cursor:pointer;padding:2px;border-radius:6px}
.pc-session:hover .pc-more{opacity:1}
.pc-menu{position:absolute;right:4px;top:34px;background:#fff;border:1px solid #e5e7eb;border-radius:10px;box-shadow:0 8px 24px rgba(0,0,0,.08);padding:4px;z-index:5;min-width:110px}
.pc-menu button{display:block;width:100%;text-align:left;border:none;background:transparent;padding:8px 10px;font-size:12px;border-radius:6px;cursor:pointer;color:#3c4043}
.pc-menu button:hover{background:#f4f4f5}
.pc-menu button.danger{color:#c0392b}
.pc-session-empty{color:#9aa0a6;font-size:12px;padding:12px 8px}
.pc-clear-history{margin:8px 4px;border:none;background:transparent;color:#8b9198;font-size:12px;text-align:left;padding:8px;border-radius:8px;cursor:pointer}
.pc-clear-history:hover{background:#ececee;color:#c0392b}
.pc-sidebar-foot{display:flex;align-items:center;gap:8px;font-size:12px;color:#6b7280;padding:10px 6px;border-top:1px solid #ececee}
.pc-user-dot{width:22px;height:22px;border-radius:50%;background:#dfe3e8}
.pc-main{flex:1;display:flex;flex-direction:column;min-width:0;background:#fff;padding-bottom:56px;box-sizing:border-box}
.pc-topbar{display:flex;align-items:center;justify-content:space-between;padding:10px 18px;border-bottom:1px solid #f1f1f2;min-height:44px;box-sizing:border-box}
.pc-topbar-title{font-size:13px;color:#6b7280}
.pc-model-label select{max-width:180px;font-size:12px;padding:4px;color:inherit}
.sr-only{position:absolute;width:1px;height:1px;padding:0;margin:-1px;overflow:hidden;clip:rect(0,0,0,0);white-space:nowrap;border:0}
.pc-scroll{flex:1;overflow-y:auto;padding:28px 16px 16px}
.pc-center{max-width:780px;margin:0 auto}
.pc-welcome{text-align:center;padding:14vh 12px 0}
.pc-welcome-mark{width:44px;height:44px;border-radius:12px;background:#1f2328;color:#fff;display:flex;align-items:center;justify-content:center;margin:0 auto 18px;font-size:15px;font-weight:600}
.pc-welcome h1{font-size:26px;font-weight:600;margin:0 0 10px;color:#1f2328}
.pc-welcome p{color:#6b7280;font-size:14px;margin:0 0 26px}
.pc-example-head{margin-bottom:10px;font-size:12px;color:#9aa0a6}
.pc-refresh{display:inline-flex;align-items:center;gap:5px;margin-top:14px;border:none;background:transparent;color:#7b8794;font-size:12px;cursor:pointer;padding:5px 8px;border-radius:6px}
.pc-refresh:hover{background:#f3f5f7;color:#4f7ea8}
.pc-examples{display:flex;flex-wrap:wrap;gap:10px;justify-content:center}
.pc-example{border:1px solid #e5e7eb;background:#fff;color:#3c4043;font-size:13px;padding:9px 14px;border-radius:999px;cursor:pointer}
.pc-example:hover{border-color:#c9d3dd;background:#fafafa}
.pc-messages{display:flex;flex-direction:column;gap:26px;padding-bottom:8px}
.pc-msg{display:flex;flex-direction:column}
.pc-msg.is-user{align-items:flex-end}
.pc-user-bubble{background:#f3f4f6;color:#1f2328;padding:10px 16px;border-radius:18px;max-width:76%;font-size:15px;line-height:1.6;white-space:pre-wrap}
.pc-ai-body{font-size:15px;line-height:1.85;color:#1f2328;overflow-wrap:anywhere}
.pc-actions{display:flex;gap:4px;margin-top:8px;color:#9aa0a6}
.pc-actions button{border:none;background:transparent;color:#9aa0a6;width:28px;height:28px;border-radius:6px;cursor:pointer;display:flex;align-items:center;justify-content:center}
.pc-actions button:hover{background:#f4f4f5;color:#3c4043}

.pc-scroll-bottom{position:absolute;bottom:86px;left:50%;transform:translateX(-50%);width:34px;height:34px;border-radius:50%;border:1px solid #e5e7eb;background:#fff;color:#6b7280;box-shadow:0 4px 14px rgba(0,0,0,.12);display:flex;align-items:center;justify-content:center;cursor:pointer;z-index:8}
.pc-main{position:relative}
.pc-notice{display:flex;align-items:center;gap:8px;margin-top:8px;font-size:12px;color:#9a6b3f;background:#fbf7f1;border-radius:8px;padding:7px 10px}
.pc-notice button{border:none;background:transparent;color:#4f7ea8;font-size:12px;cursor:pointer;padding:0}
.pc-trace{margin-bottom:10px}
.pc-trace-head{display:inline-flex;align-items:center;gap:8px;border:none;background:transparent;border-radius:6px;padding:2px 0;font-size:13px;color:#9aa0a6;cursor:pointer}
.pc-trace-head:hover{color:#6b7280}
.pc-trace-steps{margin-top:6px;padding-left:4px;display:flex;flex-direction:column;gap:6px}
.pc-trace-step{display:flex;flex-direction:column;gap:2px;font-size:13px;line-height:1.5;color:#6b7280;min-width:0}
.pc-step-line{display:flex;align-items:center;gap:8px;min-width:0}
.pc-step-label{flex:0 0 auto;white-space:nowrap;min-width:0;color:#6b7280}
.pc-step-summary{font-size:12px;color:#8b9198;margin-left:21px;line-height:1.55;overflow:hidden;display:-webkit-box;-webkit-line-clamp:2;-webkit-box-orient:vertical;word-break:break-word}
.pc-step-full{margin:4px 0 2px 21px;padding:8px 10px;background:#fafafa;border-radius:8px;font-size:12px;line-height:1.6;color:#6b7280;white-space:pre-wrap;word-break:break-word;max-height:200px;overflow:auto}
.pc-step-toggle{border:none;background:transparent;color:#4f7ea8;font-size:11px;cursor:pointer;padding:0 2px;flex:0 0 auto}
.pc-trace-step.done .pc-step-label{color:#6b7280}
.pc-trace-step.error .pc-step-icon,.pc-trace-step.error .pc-step-label{color:#c0392b}
.pc-trace-step.cancelled .pc-step-icon,.pc-trace-step.cancelled .pc-step-label{color:#9aa0a6}
.pc-trace-step.skipped .pc-step-icon,.pc-trace-step.skipped .pc-step-label{color:#9aa0a6}
.pc-trace-step.insufficient .pc-step-icon,.pc-trace-step.insufficient .pc-step-label{color:#9a6b3f}

.pc-agent{margin-bottom:10px}
.pc-agent-head{display:inline-flex;align-items:center;gap:8px;border:1px solid #e5e7eb;background:#fafafa;border-radius:999px;padding:6px 12px;font-size:12px;color:#6b7280;cursor:pointer}
.pc-agent-dot{width:7px;height:7px;border-radius:50%;background:#9aa0a6}
.pc-agent-dot.busy{background:#4f7ea8;animation:pulse 1.2s infinite}
@keyframes pulse{0%,100%{opacity:1}50%{opacity:.35}}
.pc-agent-steps{margin-top:8px;border-left:2px solid #ececee;padding-left:14px;display:flex;flex-direction:column;gap:8px}
.pc-agent-step{display:flex;align-items:center;gap:8px;font-size:12px;color:#6b7280}
.pc-step-icon{width:16px;height:16px;color:#4f7ea8;display:flex;align-items:center;justify-content:center}
.pc-step-detail{color:#9aa0a6}
.spin{animation:spin 1s linear infinite}
@keyframes spin{from{transform:rotate(0)}to{transform:rotate(360deg)}}
.pc-sources{margin-top:10px}
.pc-sources-head{display:inline-flex;align-items:center;gap:6px;border:none;background:transparent;color:#6b7280;font-size:13px;cursor:pointer;padding:4px 0}
.pc-source-list{margin-top:6px;display:flex;flex-direction:column;gap:6px}
.pc-source{display:flex;align-items:center;gap:8px;font-size:12px;color:#4b5563;text-decoration:none;padding:6px 8px;border-radius:8px;background:#fafafa}
.pc-source:hover{background:#f3f4f6}
.pc-source-index{width:22px;height:22px;border-radius:6px;background:#eef3f8;color:#4f7ea8;display:flex;align-items:center;justify-content:center;font-size:11px}
.pc-source-title{flex:1;overflow:hidden;text-overflow:ellipsis;white-space:nowrap}
.pc-source-date{color:#9aa0a6}
.pc-typing{display:flex;gap:4px;margin-top:6px}
.pc-typing span{width:5px;height:5px;border-radius:50%;background:#c4c7cc;animation:bounce 1.2s infinite}
.pc-typing span:nth-child(2){animation-delay:.15s}.pc-typing span:nth-child(3){animation-delay:.3s}
@keyframes bounce{0%,60%,100%{transform:translateY(0);opacity:.5}30%{transform:translateY(-3px);opacity:1}}
.pc-composer-wrap{padding:12px 16px 18px;background:#fff}
.pc-composer{max-width:780px;margin:0 auto;display:flex;align-items:flex-end;gap:8px;border:1px solid #d9dce1;border-radius:26px;padding:8px 8px 8px 16px;box-shadow:0 2px 8px rgba(0,0,0,.04)}
.pc-composer textarea{flex:1;border:none;outline:none;resize:none;font-size:15px;line-height:1.6;max-height:180px;padding:6px 0;background:transparent;font-family:inherit;color:#1f2328}
.pc-send{width:36px;height:36px;border-radius:50%;border:none;background:#1f2328;color:#fff;display:flex;align-items:center;justify-content:center;cursor:pointer;flex:0 0 36px}
.pc-send:disabled{background:#e5e7eb;color:#b0b4ba;cursor:default}
.pc-send.stop{background:#f3f4f6;color:#1f2328}
.pc-new-btn{border:1.5px solid #1f2328;border-radius:50%;color:#1f2328;width:30px;height:30px}
.pc-disclaimer{max-width:780px;margin:8px auto 0;text-align:center;font-size:12px;color:#a0a4aa}
.markdown-body :deep(p){margin:0 0 14px}
.markdown-body :deep(h1),.markdown-body :deep(h2),.markdown-body :deep(h3){margin:18px 0 10px;font-weight:600;line-height:1.4}
.markdown-body :deep(h1){font-size:18px}
.markdown-body :deep(h2){font-size:16px}
.markdown-body :deep(h3){font-size:15px}
.markdown-body :deep(ul),.markdown-body :deep(ol){margin:0 0 14px;padding-left:22px}
.markdown-body :deep(li){margin:10px 0;padding-left:4px}
.markdown-body :deep(li)::marker{color:#77879a;font-weight:600}
.markdown-body :deep(li p){margin:0}
.markdown-body :deep(strong){font-weight:650;color:#202a35}
.markdown-body :deep(> :first-child){margin-top:0}
.markdown-body :deep(> :last-child){margin-bottom:0}
.markdown-body :deep(table){border-collapse:collapse;margin:12px 0 16px;width:100%;font-size:14px}
.markdown-body :deep(th),.markdown-body :deep(td){border:1px solid #e5e7eb;padding:8px 10px;text-align:left}
.markdown-body :deep(th){background:#fafafa;font-weight:600}
.markdown-body :deep(blockquote){margin:12px 0;padding-left:12px;border-left:3px solid #e5e7eb;color:#6b7280}
.markdown-body :deep(code){background:#f4f4f5;border-radius:4px;padding:1px 5px;font-size:13px}
.markdown-body :deep(pre){background:#f7f7f8;border-radius:10px;padding:12px;overflow-x:auto}
.markdown-body :deep(.cite){display:inline-flex;align-items:center;justify-content:center;min-width:16px;height:16px;padding:0 4px;margin-left:2px;border-radius:5px;background:#eef3f8;color:#4f7ea8;font-size:10px;font-weight:600;vertical-align:super;line-height:1}
.mobile-only{display:none}
.pc-drawer-mask{display:block;position:fixed;inset:0;background:rgba(0,0,0,.28);z-index:20}
@media (max-width:759px){
  .pc-scroll{padding:20px 14px 12px}
  .pc-welcome{padding-top:8vh}
  .pc-welcome h1{font-size:22px}
  .pc-example{font-size:12px}
  .pc-user-bubble{max-width:86%}
}
</style>
