<template>
  <div class="news-detail">
    <van-nav-bar
      title="新闻详情"
      left-text="返回"
      left-arrow
      @click-left="onClickLeft"
      fixed
    />

    <div class="detail-content" v-if="newsStore.newsDetail.id">
      <div class="title-container">
        <h1 class="title">{{ newsStore.newsDetail.title }}</h1>
        <van-button
          class="favorite-btn"
          :icon="isFavorite ? 'star' : 'star-o'"
          :class="{ 'is-favorite': isFavorite }"
          @click="toggleFavorite"
        />
      </div>

      <div class="info">
        <span>{{ newsStore.newsDetail.author }}</span>
        <span>{{ newsStore.newsDetail.publishTime }}</span>
        <span>{{ newsStore.newsDetail.views }} 阅读</span>
      </div>

      <div class="cover" v-if="newsStore.newsDetail.image">
        <img :src="newsStore.newsDetail.image" :alt="newsStore.newsDetail.title">
      </div>

      <div class="content">
        <p v-for="(paragraph, index) in contentParagraphs" :key="index">
          {{ paragraph }}
        </p>
      </div>

      <section class="nd-ai">
        <button v-if="!aiOpen" class="nd-ai-entry" @click="openAi">
          <span class="nd-ai-icon">AI</span>
          <span class="nd-ai-entry-text">
            <strong>AI 解读这篇新闻</strong>
            <small>提取核心摘要与关键要点，仅依据当前新闻原文</small>
          </span>
          <span class="nd-ai-chevron">›</span>
        </button>
        <div v-else class="nd-ai-panel">
          <div class="nd-ai-head">
            <div class="nd-ai-title"><span class="nd-ai-icon small">AI</span> 本篇解读</div>
            <div>
              <button v-if="aiTask.status==='loading'" class="nd-text-btn" @click="stopAi">停止</button>
              <button v-else class="nd-text-btn" @click="aiOpen=false">收起</button>
            </div>
          </div>
          <div v-if="aiTask.status==='loading'" class="nd-ai-progress"><span class="nd-dot"></span> 正在阅读原文并整理要点…</div>
          <div v-if="aiError" class="nd-ai-error">{{ aiError }}<button class="nd-text-btn" @click="regenerateAi">重试</button></div>
          <div v-else class="nd-ai-body" v-html="aiHtml"></div>
          <div v-if="aiTask.status==='stopped'" class="nd-ai-stopped">已停止生成，已保留已生成内容</div>
          <div v-if="aiTask.status!=='loading' && !aiError" class="nd-ai-actions">
            <button class="nd-text-btn" @click="copyAi">复制</button>
            <button class="nd-text-btn" @click="regenerateAi">重新生成</button>
            <span class="nd-ai-bound">仅依据新闻 #{{ newsId }} 原文</span>
          </div>
        </div>
      </section>

      <div class="related-news" v-if="newsStore.newsDetail.relatedNews?.length">
        <h3>相关推荐</h3>
        <div class="related-list">
          <div
            class="related-item"
            v-for="item in newsStore.newsDetail.relatedNews"
            :key="item.id"
            @click="goToRelatedNews(item.id)"
          >
            <div class="related-image">
              <img :src="item.image" :alt="item.title">
            </div>
            <div class="related-title">{{ item.title }}</div>
          </div>
        </div>
      </div>
    </div>

    <van-empty v-else description="加载中..." />
  </div>
</template>

<script setup>
import { computed, onBeforeUnmount, reactive, ref, watch } from 'vue'
import { useRoute, useRouter } from 'vue-router'
import { useNewsStore } from '../store/modules/news'
import { useHistoryStore } from '../store/modules/history'
import { useFavoriteStore } from '../store/modules/favorite'
import { useUserStore } from '../store/user'
import { showToast } from 'vant'
import { marked } from 'marked'
import DOMPurify from 'dompurify'
import { streamNewsInterpret } from '../services/ai.js'

const route = useRoute()
const router = useRouter()
const newsStore = useNewsStore()
const historyStore = useHistoryStore()
const favoriteStore = useFavoriteStore()
const userStore = useUserStore()

// 获取路由参数中的新闻ID
const newsId = computed(() => Number(route.params.id))

// 将内容拆分为段落
const contentParagraphs = computed(() => {
  if (!newsStore.newsDetail.content) return []
  return newsStore.newsDetail.content.split('\n\n').filter(p => p.trim())
})

// ---------- AI 原地解读（任务状态与展开状态分离） ----------
const aiOpen = ref(false)
const aiTask = reactive({ newsId: null, requestId: 0, status: 'idle' })
const aiContent = ref('')
const aiError = ref('')
const aiCache = new Map()
let aiController = null

const aiHtml = computed(() => {
  const value = aiContent.value || ''
  if (!value) return ''
  try { return DOMPurify.sanitize(marked.parse(value, { gfm: true, breaks: true }), { USE_PROFILES: { html: true } }) } catch (e) { return '' }
})
function cancelAi () {
  if (aiController) { aiController.abort(); aiController = null }
  aiTask.requestId += 1
  aiTask.newsId = null
  aiTask.status = 'idle'
}
function resetAi () {
  cancelAi()
  aiOpen.value = false
  aiContent.value = ''
  aiError.value = ''
}
function isCurrentTask (id, requestId) {
  return aiTask.newsId === id && aiTask.requestId === requestId
}
async function openAi () {
  if (!userStore.getLoginStatus) {
    showToast({ message: '请先登录后再使用 AI 解读', position: 'bottom' })
    router.push('/login'); return
  }
  aiOpen.value = true
  const id = newsId.value
  const cached = aiCache.get(id)
  if (cached) { aiContent.value = cached; aiTask.newsId = id; aiTask.status = 'done'; return }
  if (aiTask.status === 'loading' && aiTask.newsId === id) return
  await startAi()
}
async function startAi () {
  if (aiTask.status === 'loading') return
  const id = newsId.value
  const requestId = ++aiTask.requestId
  aiTask.newsId = id
  aiTask.status = 'loading'
  aiContent.value = ''
  aiError.value = ''
  aiController = new AbortController()
  try {
    await streamNewsInterpret(id, userStore.token, crypto.randomUUID(), (event, data) => {
      if (!isCurrentTask(id, requestId)) return
      if (event === 'delta') aiContent.value += data.text || ''
      if (event === 'error') { aiTask.status = 'error'; aiError.value = data.code === 'authentication' ? '模型服务鉴权异常，请联系管理员' : '生成失败，请稍后重试' }
      if (event === 'done' && data.status === 'complete') {
        aiTask.status = 'done'
        aiCache.set(id, aiContent.value)
      }
    }, aiController.signal)
  } catch (error) {
    if (error.name !== 'AbortError' && isCurrentTask(id, requestId)) {
      aiTask.status = 'error'; aiError.value = '生成失败，请稍后重试'
    }
  } finally {
    if (isCurrentTask(id, requestId)) aiController = null
  }
}
function stopAi () {
  if (aiController) { aiController.abort(); aiController = null }
  aiTask.requestId += 1
  aiTask.status = aiContent.value ? 'stopped' : 'idle'
}
function regenerateAi () { aiCache.delete(newsId.value); aiOpen.value = true; aiTask.status = 'idle'; startAi() }
async function copyAi () { try { await navigator.clipboard.writeText(aiContent.value); showToast('已复制') } catch (e) { showToast('复制失败') } }
onBeforeUnmount(() => { if (aiController) aiController.abort() })

// 返回上一页
const onClickLeft = () => {
  router.back()
}

// 跳转到相关新闻
const goToRelatedNews = (id) => {
  router.push(`/news/detail/${id}`)
}

// 判断当前新闻是否已收藏
const isFavorite = computed(() => {
  return favoriteStore.isFavorite(newsId.value)
})

// 切换收藏状态
const toggleFavorite = async () => {
  // 判断用户是否已登录
  if (!userStore.getLoginStatus) {
    // 未登录则跳转到登录页
    showToast({
      message: '请先登录后再收藏',
      position: 'bottom',
    })
    router.push('/login')
    return
  }

  // 已登录则调用API切换收藏状态
  const status = await favoriteStore.toggleFavorite(newsStore.newsDetail)

  if (status === true) {
    showToast({
      message: '已添加到收藏',
      position: 'bottom',
    })
  } else if (status === false) {
    showToast({
      message: '已取消收藏',
      position: 'bottom',
    })
  } else {
    // status为null表示操作失败
    showToast({
      message: '操作失败，请稍后重试',
      position: 'bottom',
    })
  }
}

// 新闻详情加载：同一组件内切换新闻 ID 时也必须重新拉取数据
let loadSeq = 0
async function loadNews (id) {
  const seq = ++loadSeq
  newsStore.newsDetail = {}
  await newsStore.getNewsDetail(id)
  if (seq !== loadSeq) return
  if (newsStore.newsDetail.id) {
    if (userStore.getLoginStatus) {
      try { await historyStore.addHistoryApi(newsStore.newsDetail.id) } catch (error) { console.error('记录浏览历史API失败:', error) }
    }
    favoriteStore.loadFavorites()
    if (userStore.getLoginStatus) {
      const result = await favoriteStore.checkFavoriteStatusApi(newsStore.newsDetail.id)
      if (result.success && !result.isLocal) {
        if (result.isFavorite && !favoriteStore.isFavorite(newsStore.newsDetail.id)) favoriteStore.addFavorite(newsStore.newsDetail)
        else if (!result.isFavorite && favoriteStore.isFavorite(newsStore.newsDetail.id)) favoriteStore.removeFavorite(newsStore.newsDetail.id)
      }
    }
  }
}
watch(newsId, (id, old) => {
  if (id === old) return
  resetAi()
  loadNews(id)
}, { immediate: true })
</script>

<style scoped>
.news-detail {
  padding-top: 46px;
  background-color: #fff;
  min-height: 100vh;
}

.detail-content {
  padding: 16px;
}

.title-container {
  display: flex;
  align-items: flex-start;
  justify-content: space-between;
  margin-bottom: 12px;
}

.title {
  font-size: 22px;
  font-weight: bold;
  line-height: 1.4;
  margin: 0;
  flex: 1;
}

.favorite-btn {
  flex-shrink: 0;
  margin-left: 10px;
  padding: 0;
  width: 36px;
  height: 36px;
  border-radius: 50%;
}

.favorite-btn.is-favorite {
  color: #ff9500;
}

.info {
  display: flex;
  font-size: 12px;
  color: #999;
  margin-bottom: 16px;
}

.info span {
  margin-right: 12px;
}

.cover {
  margin-bottom: 16px;
}

.cover img {
  width: 100%;
  border-radius: 4px;
}

.content {
  font-size: 16px;
  line-height: 1.8;
  color: #333;
}

.content p {
  margin-bottom: 16px;
  text-align: justify;
}

.related-news {
  margin-top: 24px;
  padding-top: 16px;
  border-top: 8px solid #f5f5f5;
}

.related-news h3 {
  font-size: 18px;
  margin: 0 0 16px;
}

.related-list {
  display: flex;
  flex-direction: column;
  gap: 12px;
}

.related-item {
  display: flex;
  align-items: center;
  padding: 10px;
  border-radius: 10px;
  cursor: pointer;
  transition: background .15s;
}

.related-item:hover {
  background: #f7f8fa;
}

.related-image {
  width: 80px;
  height: 60px;
  margin-right: 12px;
  flex-shrink: 0;
}

.related-image img {
  width: 100%;
  height: 100%;
  object-fit: cover;
  border-radius: 4px;
}

.related-title {
  font-size: 14px;
  line-height: 1.4;
  flex: 1;
}

/* AI 原地解读 */
.nd-ai { margin: 26px 0 30px; border-top: 1px solid #f1f1f2; padding-top: 20px; }
.nd-ai-entry { width: 100%; display: flex; align-items: center; gap: 12px; border: 1px solid #e5e7eb; background: #fafafa; border-radius: 14px; padding: 14px 16px; cursor: pointer; text-align: left; }
.nd-ai-entry:hover { border-color: #c9d3dd; }
.nd-ai-icon { width: 30px; height: 30px; border-radius: 9px; background: #1f2328; color: #fff; font-size: 11px; display: flex; align-items: center; justify-content: center; font-weight: 600; flex: 0 0 30px; }
.nd-ai-icon.small { width: 22px; height: 22px; border-radius: 7px; font-size: 9px; flex-basis: 22px; }
.nd-ai-entry-text { flex: 1; display: flex; flex-direction: column; gap: 3px; }
.nd-ai-entry-text strong { font-size: 14px; font-weight: 600; color: #1f2328; }
.nd-ai-entry-text small { font-size: 12px; color: #8b9198; }
.nd-ai-chevron { color: #9aa0a6; font-size: 18px; }
.nd-ai-panel { border: 1px solid #e7eaee; background: #fff; border-radius: 16px; padding: 18px 18px 14px; box-shadow: 0 6px 24px rgba(31,35,40,.05); }
.nd-ai-head { display: flex; align-items: center; justify-content: space-between; margin-bottom: 10px; }
.nd-ai-title { display: flex; align-items: center; gap: 8px; font-size: 13px; font-weight: 600; color: #3c4043; }
.nd-text-btn { border: none; background: transparent; color: #4f7ea8; font-size: 12px; cursor: pointer; padding: 4px 6px; border-radius: 6px; }
.nd-text-btn:hover { background: #f3f6f9; }
.nd-ai-progress { display: flex; align-items: center; gap: 8px; font-size: 12px; color: #8b9198; margin: 4px 0 10px; }
.nd-dot { width: 7px; height: 7px; border-radius: 50%; background: #4f7ea8; animation: ndpulse 1.2s infinite; }
@keyframes ndpulse { 0%,100% { opacity: 1 } 50% { opacity: .35 } }
.nd-ai-body { font-size: 15px; line-height: 1.8; color: #2b2f33; }
.nd-ai-body :deep(p) { margin: 0 0 10px; }
.nd-ai-body :deep(ol), .nd-ai-body :deep(ul) { margin: 4px 0 10px; padding-left: 20px; }
.nd-ai-body :deep(li) { margin: 4px 0; }
.nd-ai-body :deep(strong) { font-weight: 600; }
.nd-ai-actions { display: flex; align-items: center; gap: 4px; margin-top: 12px; border-top: 1px solid #f1f1f2; padding-top: 10px; }
.nd-ai-bound { margin-left: auto; font-size: 11px; color: #a0a4aa; }
.nd-ai-error { font-size: 13px; color: #c0392b; display: flex; align-items: center; gap: 8px; }
.nd-ai-stopped { font-size: 12px; color: #8b9198; margin-top: 8px; }
</style>
