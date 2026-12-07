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
               class="pc-session" :class="{active: session.id===activeSessionId}"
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
        <div v-if="!sessions.length" class="pc-session-empty">暂无历史会话</div>
      </div>

      <div v-if="!sidebarCollapsed" class="pc-sidebar-foot">
        <div class="pc-user-dot"></div>
        <span>本地演示账户</span>
      </div>
    </aside>

    <main class="pc-main">
      <header class="pc-topbar">
        <button class="pc-icon-btn mobile-only" title="历史会话" @click="drawerOpen=true">
          <svg viewBox="0 0 24 24" width="20" height="20"><path d="M4 6h16M4 12h16M4 18h16" stroke="currentColor" stroke-width="1.6" fill="none" stroke-linecap="round"/></svg>
        </button>
        <div class="pc-topbar-title">{{ activeSession ? activeSession.title : '新对话' }}</div>
        <button class="pc-icon-btn mobile-only" title="新建会话" @click="newChat">
          <svg viewBox="0 0 24 24" width="20" height="20"><path d="M12 5v14M5 12h14" stroke="currentColor" stroke-width="1.8" fill="none" stroke-linecap="round"/></svg>
        </button>
      </header>

      <div class="pc-scroll" ref="scrollEl">
        <div class="pc-center">
          <div v-if="!messages.length" class="pc-welcome">
            <div class="pc-welcome-mark">AI</div>
            <h1>有什么新闻想了解？</h1>
            <p>可以直接提问，也可以从下面的话题开始。</p>
            <div class="pc-examples">
              <button v-for="example in examples" :key="example" class="pc-example" @click="fillExample(example)">
                {{ example }}
              </button>
            </div>
          </div>

          <div v-else class="pc-messages">
            <div v-for="(message, index) in messages" :key="message.id || index"
                 :class="['pc-msg', message.role==='user' ? 'is-user' : 'is-ai']">
              <template v-if="message.role==='user'">
                <div class="pc-user-bubble">{{ message.content }}</div>
              </template>
              <template v-else>
                <div v-if="message.tools && message.tools.length" class="pc-agent">
                  <button class="pc-agent-head" @click="message.toolsOpen=!message.toolsOpen">
                    <span class="pc-agent-dot" :class="{busy: message.streaming}"></span>
                    <span v-if="message.streaming">正在处理：{{ runningLabel(message) }}</span>
                    <span v-else>已完成 {{ message.tools.length }} 个步骤</span>
                    <svg viewBox="0 0 24 24" width="14" height="14" :style="{transform: message.toolsOpen?'rotate(180deg)':'none'}"><path d="M6 9l6 6 6-6" stroke="currentColor" stroke-width="1.8" fill="none" stroke-linecap="round"/></svg>
                  </button>
                  <div v-if="message.toolsOpen" class="pc-agent-steps">
                    <div v-for="(tool, ti) in message.tools" :key="ti" class="pc-agent-step" :class="tool.status">
                      <span class="pc-step-icon">
                        <svg v-if="tool.status==='running'" class="spin" viewBox="0 0 24 24" width="14" height="14"><circle cx="12" cy="12" r="8" stroke="currentColor" stroke-width="2.4" fill="none" stroke-dasharray="38 14" stroke-linecap="round"/></svg>
                        <svg v-else viewBox="0 0 24 24" width="14" height="14"><path d="M5 12l4 4L19 6" stroke="currentColor" stroke-width="2" fill="none" stroke-linecap="round" stroke-linejoin="round"/></svg>
                      </span>
                      <span class="pc-step-label">{{ tool.label }}</span>
                      <span v-if="tool.detail" class="pc-step-detail">{{ tool.detail }}</span>
                    </div>
                  </div>
                </div>

                <div class="pc-ai-body markdown-body" v-html="renderMarkdown(message.content, message.streaming)"></div>
                <div v-if="message.streaming" class="pc-typing"><span></span><span></span><span></span></div>

                <div v-if="!message.streaming && message.content" class="pc-actions">
                  <button title="复制" @click="copyMessage(message)">
                    <svg viewBox="0 0 24 24" width="16" height="16"><rect x="9" y="9" width="10" height="10" rx="2" stroke="currentColor" stroke-width="1.6" fill="none"/><path d="M15 9V6a2 2 0 0 0-2-2H6a2 2 0 0 0-2 2v7a2 2 0 0 0 2 2h3" stroke="currentColor" stroke-width="1.6" fill="none"/></svg>
                  </button>
                  <button title="重新生成" @click="regenerate(message)">
                    <svg viewBox="0 0 24 24" width="16" height="16"><path d="M20 11a8 8 0 1 0-2.3 5.7M20 5v6h-6" stroke="currentColor" stroke-width="1.6" fill="none" stroke-linecap="round" stroke-linejoin="round"/></svg>
                  </button>
                </div>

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
              </template>
            </div>
          </div>
        </div>
      </div>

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
        <div class="pc-disclaimer">原型演示 · 本地模拟数据，不产生模型调用 · 回答仅供演示</div>
      </div>
    </main>
    <tab-bar v-if="isMobile" />
  </div>
</template>

<script setup>
import { computed, nextTick, onBeforeUnmount, ref } from 'vue';
import { marked } from 'marked';
import DOMPurify from 'dompurify';
import TabBar from '../components/TabBar.vue';

const sidebarCollapsed = ref(false);
const drawerOpen = ref(false);
const input = ref('');
const inputEl = ref(null);
const scrollEl = ref(null);
const generating = ref(false);
const isMobile = ref(window.innerWidth < 760);
const onResize = () => { isMobile.value = window.innerWidth < 760; };
window.addEventListener('resize', onResize);

let uid = 100;
const now = () => `m${++uid}`;
const sessions = ref([
  { id: 's1', title: '大石峡与引汉济渭对比', group: '今天' },
  { id: 's2', title: '2024 两会议程', group: '今天' },
  { id: 's3', title: '医保基金数据', group: '昨天' },
  { id: 's4', title: '九章三号量子计算', group: '更早' },
]);
const sessionGroups = computed(() => {
  const groups = [];
  for (const session of sessions.value) {
    let group = groups.find(g => g.name === session.group);
    if (!group) { group = { name: session.group, items: [] }; groups.push(group); }
    group.items.push(session);
  }
  return groups;
});
const activeSessionId = ref('');
const activeSession = computed(() => sessions.value.find(s => s.id === activeSessionId.value) || null);
const menuSession = ref('');
const messages = ref([]);
const examples = [
  '通信技术试验卫星十一号由哪种火箭发射？',
  '对比大石峡和引汉济渭两个工程的关键数据',
  '2024 年春节假期旅游数据如何？',
];

const sourcesFor = {
  simple: [{ label: 'E1', title: '我国成功发射通信技术试验卫星十一号', newsId: 3, date: '2024-01-10' }],
  compare: [
    { label: 'E1', title: '新疆大石峡水利枢纽工程正式下闸蓄水', newsId: 102, date: '2025-09-20' },
    { label: 'E2', title: '引汉济渭工程黄池沟配水枢纽正式通水', newsId: 115, date: '2025-09-14' },
  ],
};

function renderMarkdown(text, streaming) {
  let value = text || '';
  // 流式阶段补齐常见未闭合结构，避免渲染出破损标签
  if (streaming) {
    const fences = (value.match(/```/g) || []).length;
    if (fences % 2 === 1) value += '\n```';
  }
  const html = marked.parse(value, { gfm: true, breaks: true });
  return DOMPurify.sanitize(html, { USE_PROFILES: { html: true } });
}

function toggleSidebar() {
  if (isMobile.value) { drawerOpen.value = !drawerOpen.value; return; }
  sidebarCollapsed.value = !sidebarCollapsed.value;
}
function newChat() {
  stopGeneration();
  activeSessionId.value = '';
  messages.value = [];
  input.value = '';
  drawerOpen.value = false;
  nextTick(() => inputEl.value && inputEl.value.focus());
}
function selectSession(id) {
  activeSessionId.value = id;
  drawerOpen.value = false;
  menuSession.value = '';
  // 原型：为演示会话预置一条已完成的复杂回答
  if (id === 's1') {
    messages.value = [{ id: now(), role: 'user', content: '对比大石峡和引汉济渭两个工程的关键数据' }, {
      id: now(), role: 'assistant', streaming: false, toolsOpen: false, sourcesOpen: false,
      content: '大石峡水利枢纽与引汉济渭黄池沟配水枢纽的关键数据对比如下：\n\n| 项目 | 大石峡水利枢纽 | 引汉济渭黄池沟配水枢纽 |\n| --- | --- | --- |\n| 最大坝高 | **247 米**<sup class="cite">1</sup> | 报道未披露 |\n| 年调水量 | 报道未披露 | **15 亿立方米**<sup class="cite">2</sup> |\n| 完工/受益 | 计划 2026 年全面完工 | 受益人口超过 1400 万 |\n\n**结论**：两项工程分别在不同指标上具有代表性；原文未披露的数据已在表中明确标注。',
      tools: [
        { label: '检索相关新闻', status: 'done', detail: '找到 6 条相关报道' },
        { label: '读取新闻原文', status: 'done', detail: '大石峡、引汉济渭' },
        { label: '整理回答', status: 'done', detail: '2 条引用' },
      ],
      sources: sourcesFor.compare,
    }];
  } else {
    messages.value = [];
  }
  nextTick(scrollToBottom);
}
function openMenu(id) { menuSession.value = menuSession.value === id ? '' : id; }
function renameSession(session) {
  const title = window.prompt('重命名会话', session.title);
  if (title && title.trim()) session.title = title.trim();
  menuSession.value = '';
}
function deleteSession(session) {
  sessions.value = sessions.value.filter(item => item.id !== session.id);
  if (activeSessionId.value === session.id) { activeSessionId.value = ''; messages.value = []; }
  menuSession.value = '';
}
function fillExample(example) { input.value = example; nextTick(() => { autoGrow(); inputEl.value && inputEl.value.focus(); }); }
function autoGrow() {
  const el = inputEl.value;
  if (!el) return;
  el.style.height = 'auto';
  el.style.height = Math.min(el.scrollHeight, 180) + 'px';
}
function scrollToBottom() { if (scrollEl.value) scrollEl.value.scrollTop = scrollEl.value.scrollHeight; }

let timer = null;
let currentMessage = null;
let streamText = '';
function stopGeneration() {
  if (timer) { clearInterval(timer); timer = null; }
  if (currentMessage) { currentMessage.streaming = false; currentMessage = null; }
  generating.value = false;
}
function isComplex(question) {
  return /对比|分别|比较|统计|多少条|跨|时间线/.test(question);
}
function answerFor(question) {
  if (isComplex(question)) {
    return '大石峡水利枢纽与引汉济渭黄池沟配水枢纽的关键数据对比如下：\n\n| 项目 | 大石峡水利枢纽 | 引汉济渭黄池沟配水枢纽 |\n| --- | --- | --- |\n| 最大坝高 | **247 米**<sup class="cite">1</sup> | 报道未披露 |\n| 年调水量 | 报道未披露 | **15 亿立方米**<sup class="cite">2</sup> |\n\n**结论**：原文未披露的数据已在表中明确标注，避免把缺失信息当作事实。';
  }
  return '通信技术试验卫星十一号由**长征二号丁运载火箭**发射<sup class="cite">1</sup>。该卫星于 2024 年 1 月 10 日在西昌卫星发射中心成功发射，主要用于宽带通信等关键技术验证。';
}
function startStreaming(message, text) {
  streamText = '';
  message.streaming = true;
  generating.value = true;
  currentMessage = message;
  const step = 6;
  timer = setInterval(() => {
    streamText += text.slice(streamText.length, streamText.length + step);
    message.content = streamText;
    scrollToBottom();
    if (streamText.length >= text.length) stopGeneration();
  }, 18);
}
function send() {
  const question = input.value.trim();
  if (!question || generating.value) return;
  input.value = ''; autoGrow();
  if (/这篇新闻|这个新闻|这篇报道|这篇文章|该新闻/.test(question) && !activeSessionId.value) {
    messages.value.push({ id: now(), role: 'user', content: question });
    messages.value.push({ id: now(), role: 'assistant', streaming: false, content:
      '请指定具体新闻：可以打开一篇新闻使用「AI 解读」，或在问题中补充新闻标题或关键词。'});
    nextTick(scrollToBottom);
    return;
  }
  if (!activeSessionId.value) {
    const session = { id: 's' + (++uid), title: question.slice(0, 18), group: '今天' };
    sessions.value.unshift(session); activeSessionId.value = session.id;
  }
  messages.value.push({ id: now(), role: 'user', content: question });
  const complex = isComplex(question);
  const assistant = {
    id: now(), role: 'assistant', content: '', streaming: true, toolsOpen: true, sourcesOpen: false,
    tools: complex ? [
      { label: '检索相关新闻', status: 'running', detail: '' },
      { label: '读取新闻原文', status: 'pending', detail: '' },
      { label: '整理回答', status: 'pending', detail: '' },
    ] : [],
    sources: complex ? sourcesFor.compare : sourcesFor.simple,
  };
  messages.value.push(assistant);
  nextTick(scrollToBottom);
  const begin = () => startStreaming(assistant, answerFor(question));
  if (complex) {
    let step = 0;
    const advance = () => {
      if (step > 0) assistant.tools[step - 1].status = 'done';
      if (step < assistant.tools.length) {
        assistant.tools[step].status = 'running';
        assistant.tools[step].detail = step === 0 ? '正在检索…' : step === 1 ? '正在读取…' : '正在整理…';
        step += 1;
        setTimeout(advance, 650);
      } else { begin(); }
    };
    advance();
  } else {
    begin();
  }
}
function runningLabel(message) {
  const running = (message.tools || []).find(t => t.status === 'running');
  return running ? running.label : '正在生成回答';
}
async function copyMessage(message) {
  try { await navigator.clipboard.writeText(message.content); } catch (e) { /* 原型忽略 */ }
}
function regenerate(message) {
  if (generating.value) return;
  const index = messages.value.indexOf(message);
  const question = index > 0 && messages.value[index - 1].role === 'user' ? messages.value[index - 1].content : '';
  message.content = '';
  message.tools = isComplex(question) ? [
    { label: '检索相关新闻', status: 'done', detail: '找到相关报道' },
    { label: '读取新闻原文', status: 'done', detail: '已读取' },
    { label: '整理回答', status: 'done', detail: '完成' },
  ] : [];
  message.toolsOpen = false;
  startStreaming(message, answerFor(question));
}
onBeforeUnmount(() => { window.removeEventListener('resize', onResize); stopGeneration(); });
</script>

<style scoped>
.pc-root{display:flex;height:100vh;background:#fff;color:#1f2328;font-family:-apple-system,BlinkMacSystemFont,"Segoe UI",Helvetica,Arial,sans-serif}
.pc-sidebar{width:268px;flex:0 0 268px;background:#f7f7f8;border-right:1px solid #ececee;display:flex;flex-direction:column;padding:12px;box-sizing:border-box;transition:width .18s ease,flex-basis .18s ease}
.pc-sidebar.collapsed{width:64px;flex-basis:64px;align-items:center;padding:12px 8px}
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
.pc-sidebar-foot{display:flex;align-items:center;gap:8px;font-size:12px;color:#6b7280;padding:10px 6px;border-top:1px solid #ececee}
.pc-user-dot{width:22px;height:22px;border-radius:50%;background:#dfe3e8}
.pc-main{flex:1;display:flex;flex-direction:column;min-width:0;background:#fff}
.pc-topbar{display:flex;align-items:center;justify-content:space-between;padding:10px 18px;border-bottom:1px solid #f1f1f2;min-height:44px;box-sizing:border-box}
.pc-topbar-title{font-size:13px;color:#6b7280}
.pc-scroll{flex:1;overflow-y:auto;padding:28px 16px 16px}
.pc-center{max-width:780px;margin:0 auto}
.pc-welcome{text-align:center;padding:14vh 12px 0}
.pc-welcome-mark{width:44px;height:44px;border-radius:12px;background:#1f2328;color:#fff;display:flex;align-items:center;justify-content:center;margin:0 auto 18px;font-size:15px;font-weight:600}
.pc-welcome h1{font-size:26px;font-weight:600;margin:0 0 10px;color:#1f2328}
.pc-welcome p{color:#6b7280;font-size:14px;margin:0 0 26px}
.pc-examples{display:flex;flex-wrap:wrap;gap:10px;justify-content:center}
.pc-example{border:1px solid #e5e7eb;background:#fff;color:#3c4043;font-size:13px;padding:9px 14px;border-radius:999px;cursor:pointer}
.pc-example:hover{border-color:#c9d3dd;background:#fafafa}
.pc-messages{display:flex;flex-direction:column;gap:26px;padding-bottom:8px}
.pc-msg{display:flex;flex-direction:column}
.pc-msg.is-user{align-items:flex-end}
.pc-user-bubble{background:#f3f4f6;color:#1f2328;padding:10px 16px;border-radius:18px;max-width:76%;font-size:15px;line-height:1.6;white-space:pre-wrap}
.pc-ai-body{font-size:16px;line-height:1.75;color:#1f2328}
.pc-actions{display:flex;gap:4px;margin-top:8px;color:#9aa0a6}
.pc-actions button{border:none;background:transparent;color:#9aa0a6;width:28px;height:28px;border-radius:6px;cursor:pointer;display:flex;align-items:center;justify-content:center}
.pc-actions button:hover{background:#f4f4f5;color:#3c4043}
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
.pc-sources-head{display:inline-flex;align-items:center;gap:6px;border:none;background:transparent;color:#6b7280;font-size:12px;cursor:pointer;padding:4px 0}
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
.pc-disclaimer{max-width:780px;margin:8px auto 0;text-align:center;font-size:11px;color:#a0a4aa}
.markdown-body :deep(p){margin:0 0 14px}
.markdown-body :deep(h1),.markdown-body :deep(h2),.markdown-body :deep(h3){margin:18px 0 10px;font-weight:600;line-height:1.4}
.markdown-body :deep(ul),.markdown-body :deep(ol){margin:0 0 14px;padding-left:22px}
.markdown-body :deep(li){margin:4px 0}
.markdown-body :deep(table){border-collapse:collapse;margin:12px 0 16px;width:100%;font-size:14px}
.markdown-body :deep(th),.markdown-body :deep(td){border:1px solid #e5e7eb;padding:8px 10px;text-align:left}
.markdown-body :deep(th){background:#fafafa;font-weight:600}
.markdown-body :deep(blockquote){margin:12px 0;padding-left:12px;border-left:3px solid #e5e7eb;color:#6b7280}
.markdown-body :deep(code){background:#f4f4f5;border-radius:4px;padding:1px 5px;font-size:13px}
.markdown-body :deep(pre){background:#f7f7f8;border-radius:10px;padding:12px;overflow-x:auto}
.markdown-body :deep(.cite){display:inline-flex;align-items:center;justify-content:center;min-width:16px;height:16px;padding:0 4px;margin-left:2px;border-radius:5px;background:#eef3f8;color:#4f7ea8;font-size:10px;font-weight:600;vertical-align:super;line-height:1}
.mobile-only{display:none}
.pc-drawer-mask{display:none}
@media (max-width:759px){
  .pc-sidebar{position:fixed;left:0;top:0;bottom:0;z-index:30;transform:translateX(-100%);width:280px;flex-basis:280px;transition:transform .2s ease}
  .pc-sidebar.mobile-open{transform:translateX(0)}
  .pc-drawer-mask{display:block;position:fixed;inset:0;background:rgba(0,0,0,.28);z-index:20}
  .mobile-only{display:flex}
  .pc-scroll{padding:20px 14px 12px}
  .pc-welcome{padding-top:8vh}
  .pc-welcome h1{font-size:22px}
  .pc-main{padding-bottom:52px;box-sizing:border-box}
  .pc-example{font-size:12px}
  .pc-user-bubble{max-width:86%}
}
</style>
