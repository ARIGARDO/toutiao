<template>
  <div class="ai-chat-container">
    <van-nav-bar title="AI问答" fixed />
    <div class="chat-content">
      <div class="toolbar">
        <van-button size="small" @click="createManually" :disabled="isLoading">新建会话</van-button>
        <select v-model="conversationId" @change="loadHistory" :disabled="isLoading" aria-label="选择会话">
          <option value="">选择会话</option>
          <option v-for="item in conversations" :key="item.id" :value="item.id">{{ item.title }}</option>
        </select>
        <van-button v-if="conversationId" size="small" @click="renameConversation" :disabled="isLoading">重命名</van-button>
        <van-button v-if="conversationId" size="small" @click="deleteConversation" :disabled="isLoading">删除</van-button>
      </div>
      <div class="toolbar">
        <label><input type="radio" value="all" v-model="scope" :disabled="isLoading"> 全部新闻</label>
        <label><input type="radio" value="news" v-model="scope" :disabled="isLoading || !newsId"> 当前新闻</label>
        <span v-if="scope === 'news' && newsId">新闻 #{{ newsId }}</span>
      </div>
      <div class="toolbar">
        <label><input type="radio" value="auto" v-model="mode" :disabled="isLoading"> 自动</label>
        <label><input type="radio" value="rag" v-model="mode" :disabled="isLoading"> 仅RAG</label>
        <label><input type="radio" value="agent" v-model="mode" :disabled="isLoading"> 仅Agent</label>
      </div>
      <div class="messages-container" ref="messagesContainer">
        <div v-for="(message, index) in messages" :key="message.id || index"
             :class="['message', message.role === 'user' ? 'user-message' : 'ai-message']">
          <div class="message-content">
            <div class="plain-message">{{ message.content }}</div>
            <small v-if="message.route">路由：{{ routeLabel(message.route) }}<span v-if="message.elapsed !== undefined && message.elapsed !== null"> · {{ message.elapsed }} 秒</span></small>
            <div v-if="message.tools && message.tools.length" class="tool-trace">
              <div v-for="(tool, ti) in message.tools" :key="ti" :class="['tool-item', tool.status]">
                <span class="tool-name">{{ toolLabel(tool.tool) }}</span>
                <small>{{ tool.status === 'running' ? '执行中…' : (tool.summary || tool.status) }}</small>
              </div>
            </div>
            <small v-if="message.provisional">生成中，内容尚未校验</small>
            <small v-if="message.notice">{{ message.notice }}</small>
            <div v-for="citation in message.citations || []" :key="citation.label" class="citation">
              <button type="button" @click="openCitation(citation)">{{ citation.label }} · {{ citation.title }}</button>
              <small v-if="citation.snapshot">历史引用快照，来源当前状态未知</small>
            </div>
          </div>
        </div>
      </div>
      <div class="input-container">
        <van-field v-model="userInput" rows="1" autosize type="textarea" placeholder="请输入问题..."
                   class="chat-input" @keypress.enter.prevent="sendMessage" />
        <van-button v-if="isLoading" @click="stop">停止</van-button>
        <van-button v-else type="primary" class="send-button" :disabled="!userInput.trim()" @click="sendMessage">发送</van-button>
        <van-button v-if="!isLoading && conversationId && messages.some(m => m.role === 'assistant')"
                    @click="regenerate">重新生成</van-button>
      </div>
    </div>
    <tab-bar />
  </div>
</template>

<script setup>
import { ref, computed, onMounted, onBeforeUnmount, onActivated, onDeactivated, nextTick, watch } from 'vue';
import { useRoute, useRouter } from 'vue-router';
import { showToast, showConfirmDialog } from 'vant';
import TabBar from '../components/TabBar.vue';
import { useUserStore } from '../store/user';
import { aiRequest, streamChat } from '../services/ai.js';

const route = useRoute(), router = useRouter(), user = useUserStore();
const messages = ref([]), userInput = ref(''), messagesContainer = ref(null);
const conversations = ref([]), conversationId = ref(''), isLoading = ref(false);
const mode = ref('auto');
const newsId = computed(() => {
  const raw = String(route.query.news_id || '');
  const value = Number(raw);
  return /^[1-9]\d*$/.test(raw) && Number.isSafeInteger(value) ? value : null;
});
const scope = ref(newsId.value ? 'news' : 'all');
let controller = null, operationGeneration = 0;
let historyGeneration = 0, listGeneration = 0;
const token = () => user.token;

async function refreshConversations() {
  const identity = token(), generation = ++listGeneration;
  const data = await aiRequest('/conversations', identity);
  if (generation === listGeneration && identity === token()) conversations.value = data.conversations;
}
async function loadHistory() {
  const id = conversationId.value, identity = token(), generation = ++historyGeneration;
  if (!id) { messages.value = []; return; }
  messages.value = [];
  try {
    const data = await aiRequest(`/conversations/${encodeURIComponent(id)}`, identity);
    if (generation === historyGeneration && id === conversationId.value && identity === token()) messages.value = data.messages;
  } catch (error) { if (generation === historyGeneration && identity === token()) showToast(error.message); }
}
async function newConversation(signal) {
  const identity = token();
  try {
    const selected = await aiRequest('/models', identity, { signal });
    if (!selected.models.length) throw new Error('当前没有可用模型');
    if (identity !== token() || signal?.aborted) return;
    const created = await aiRequest('/conversations', identity, { method: 'POST',
      signal, body: JSON.stringify({ title: '新会话', model_id: selected.models[0].id }) });
    if (identity !== token() || signal?.aborted) return;
    historyGeneration++;
    conversationId.value = created.id; messages.value = [];
    await refreshConversations();
  } catch (error) { if (error.name !== 'AbortError') showToast(error.message); }
}
async function createManually() {
  if (isLoading.value) return;
  ++operationGeneration;
  controller = new AbortController(); isLoading.value = true;
  try { await newConversation(controller.signal); }
  finally { controller = null; isLoading.value = false; }
}
async function renameConversation() {
  const title = window.prompt('输入新的会话名称');
  if (!title || !title.trim()) return;
  try {
    await aiRequest(`/conversations/${encodeURIComponent(conversationId.value)}`, token(),
      { method: 'PATCH', body: JSON.stringify({ title: title.trim() }) });
    await refreshConversations();
  } catch (error) { showToast(error.message); }
}
async function deleteConversation() {
  const id = conversationId.value, identity = token();
  let deletionStarted = false;
  try {
    await showConfirmDialog({ title: '删除会话', message: '删除后将无法恢复，确定删除？' });
    if (id !== conversationId.value || identity !== token() || isLoading.value) return;
    ++operationGeneration;
    controller = new AbortController(); isLoading.value = true;
    try {
      deletionStarted = true;
      await aiRequest(`/conversations/${encodeURIComponent(id)}`, identity,
        { method: 'DELETE', signal: controller.signal });
      if (id !== conversationId.value || identity !== token()) return;
      historyGeneration++;
      conversationId.value = ''; messages.value = [];
      await refreshConversations();
    } finally { controller = null; isLoading.value = false; }
  } catch (error) {
    if (deletionStarted && id === conversationId.value && identity === token()) {
      historyGeneration++; conversationId.value = ''; messages.value = [];
      showToast('删除结果未知，请刷新会话列表');
    } else if (error !== 'cancel') showToast(error.message || '操作已取消');
  }
}
function openCitation(item) {
  if (Number.isSafeInteger(item.news_id) && item.news_id > 0) router.push(`/news/detail/${item.news_id}`);
}
const routeLabels = { rag: '标准RAG', agent: 'Agent', stats: '统计服务' };
const toolLabels = { search_news: '检索新闻', news_detail: '读取原文', news_stats: '新闻统计' };
function routeLabel(route) { return routeLabels[route] || route; }
function toolLabel(tool) { return toolLabels[tool] || tool; }
function ensureTools(message) { if (!message.tools) message.tools = []; return message.tools; }
const errorMessages = {
  rate_limited: '请求过于频繁，请稍后重试',
  user_busy: '已有请求正在处理，请稍后重试',
  global_busy: '当前服务繁忙，请稍后重试',
  service_error: '服务暂时不可用，请稍后重试',
  timeout: '请求超时，请稍后重试',
  outcome_unknown: '服务端结果待确认，请刷新会话',
  request_conflict: '请求标识冲突，请重新发起',
  not_found: '会话或请求不存在',
};
function stop() { operationGeneration++; controller?.abort(); }
async function run(question, regenerate = false) {
  if (isLoading.value) return;
  const generation = ++operationGeneration;
  historyGeneration++;
  controller = new AbortController(); isLoading.value = true;
  const signal = controller.signal;
  let current;
  let shouldReload = false;
  try {
    if (!conversationId.value) { await newConversation(signal); if (!conversationId.value) return; }
    if (signal.aborted || generation !== operationGeneration) return;
    if (!regenerate && scope.value === 'news' && !newsId.value) { showToast('请选择当前新闻'); return; }
    const conversation = conversationId.value;
    if (!regenerate) messages.value.push({ role: 'user', content: question });
    messages.value.push({ role: 'assistant', content: '', citations: [], provisional: true });
    current = messages.value[messages.value.length - 1];
    const key = crypto.randomUUID();
    await streamChat(conversation, token(), key,
      { question, news_id: scope.value === 'news' ? newsId.value : null, mode: mode.value }, (event, data) => {
        if (event === 'delta') current.content += data.text;
        if (event === 'route') current.route = data.route;
        if (event === 'tool_start') ensureTools(current).push({ tool: data.tool, status: 'running', summary: '' });
        if (event === 'tool_result') {
          const tools = ensureTools(current);
          const target = [...tools].reverse().find(t => t.tool === data.tool && t.status === 'running');
          if (target) { target.status = data.status; target.summary = data.summary || data.status; }
        }
        if (event === 'tool_end') {
          if (data && data.budget && data.budget.elapsed_seconds !== undefined) current.elapsed = data.budget.elapsed_seconds;
          if (data && data.budget) ensureTools(current);
        }
        if (event === 'error') { current.content = ''; current.notice = errorMessages[data.code] || '请求未完成，请稍后重试'; current.provisional = false; }
        if (event === 'done') {
          current.provisional = false;
          if (data.duplicate) { current.content = ''; current.notice = '请求已存在，请刷新会话查看结果'; return; }
          const result = data.result || {};
          if (result.route) current.route = result.route;
          if (result.budget && result.budget.elapsed_seconds !== undefined) current.elapsed = result.budget.elapsed_seconds;
          if (result.tool_trace) ensureTools(current);
          if (result.status === 'complete' || result.status === 'partial') {
            current.content = result.answer; current.citations = result.citations || [];
            shouldReload = true;
            if (result.status === 'partial') current.notice = '部分问题缺少证据';
          } else { current.content = ''; current.notice = `未生成完整回答：${result.status || '未知状态'}`; }
        }
      }, signal, regenerate);
    if (shouldReload) await loadHistory();
  } catch (error) {
    if (current) {
      current.provisional = false;
      if (error.name === 'AbortError') {
        current.notice = '已停止接收，服务端状态待确认；以下内容未经校验';
      } else {
        current.content = '';
        current.notice = error.message || '请求中断';
      }
    }
  } finally { controller = null; isLoading.value = false; }
}
async function sendMessage() {
  const text = userInput.value.trim();
  if (!text || isLoading.value) return;
  userInput.value = '';
  await run(text);
}
async function regenerate() { await run('', true); }
watch(newsId, value => { if (value) scope.value = 'news'; else if (scope.value === 'news') scope.value = 'all'; });
watch(() => user.token, () => {
  historyGeneration++; listGeneration++; stop();
  conversationId.value = ''; messages.value = []; conversations.value = [];
  if (token()) refreshConversations().catch(error => showToast(error.message));
});
watch(messages, () => nextTick(() => { if (messagesContainer.value) messagesContainer.value.scrollTop = messagesContainer.value.scrollHeight; }), { deep: true });
onMounted(async () => { try { await refreshConversations(); } catch (error) { showToast(error.message); } });
onActivated(async () => { if (token()) { try { await refreshConversations(); } catch (error) { showToast(error.message); } } });
onBeforeUnmount(stop);
onDeactivated(stop);
</script>

<style scoped>
.ai-chat-container {
  display: flex;
  flex-direction: column;
  height: 100vh;
  padding-top: 46px;
  padding-bottom: 50px;
  box-sizing: border-box;
}

.chat-content {
  flex: 1;
  display: flex;
  flex-direction: column;
  overflow: hidden;
}

.messages-container {
  flex: 1;
  overflow-y: auto;
  padding: 10px;
}

.message {
  margin-bottom: 10px;
  max-width: 80%;
}

.user-message {
  margin-left: auto;
}

.ai-message {
  margin-right: auto;
}

.message-content {
  padding: 10px;
  border-radius: 10px;
  word-break: break-word;
}

.user-message .message-content {
  background-color: #007aff;
  color: white;
}

.ai-message .message-content {
  background-color: #f2f2f2;
  color: #333;
}

.input-container {
  display: flex;
  padding: 10px;
  border-top: 1px solid #eee;
  background-color: #fff;
}

.chat-input {
  flex: 1;
  margin-right: 10px;
}

.send-button {
  align-self: flex-end;
}

/* Markdown 样式 */
.message-content pre {
  background-color: #f8f8f8;
  padding: 10px;
  border-radius: 5px;
  overflow-x: auto;
}

.message-content code {
  background-color: rgba(0, 0, 0, 0.05);
  padding: 2px 4px;
  border-radius: 3px;
}

.message-content img {
  max-width: 100%;
}

/* 打字指示器 */
.typing-indicator {
  display: flex;
  padding: 5px;
}

.typing-indicator span {
  height: 8px;
  width: 8px;
  background-color: #999;
  border-radius: 50%;
  margin: 0 2px;
  display: inline-block;
  animation: bounce 1.5s infinite ease-in-out;
}

.typing-indicator span:nth-child(2) {
  animation-delay: 0.2s;
}

.typing-indicator span:nth-child(3) {
  animation-delay: 0.4s;
}

@keyframes bounce {
  0%, 60%, 100% {
    transform: translateY(0);
  }
  30% {
    transform: translateY(-5px);
  }
}

/* Markdown样式 */
:deep(pre) {
  background-color: #f0f0f0;
  padding: 10px;
  border-radius: 4px;
  overflow-x: auto;
}

:deep(code) {
  font-family: monospace;
  background-color: #f0f0f0;
  padding: 2px 4px;
  border-radius: 4px;
}

:deep(p) {
  margin: 8px 0;
}

:deep(ul), :deep(ol) {
  padding-left: 20px;
}

:deep(a) {
  color: #1989fa;
  text-decoration: none;
}
</style>

<style scoped>
.toolbar { display: flex; align-items: center; gap: 8px; padding: 6px; flex-wrap: wrap; }
.plain-message { white-space: pre-wrap; overflow-wrap: anywhere; }
.citation { display: flex; flex-direction: column; margin-top: 8px; }
.citation button { text-align: left; }
</style>
