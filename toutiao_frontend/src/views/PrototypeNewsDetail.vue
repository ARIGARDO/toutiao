<template>
  <div class="pn-page">
    <header class="pn-topbar">
      <button class="pn-back" @click="$router.back()" title="返回">
        <svg viewBox="0 0 24 24" width="20" height="20"><path d="M15 5l-7 7 7 7" stroke="currentColor" stroke-width="1.8" fill="none" stroke-linecap="round" stroke-linejoin="round"/></svg>
      </button>
      <span class="pn-topbar-title">新闻详情</span>
      <span class="pn-topbar-space"></span>
    </header>

    <main class="pn-scroll">
      <article class="pn-article">
        <div class="pn-category">{{ article.category }}</div>
        <h1>{{ article.title }}</h1>
        <div class="pn-meta">{{ article.author }} · {{ article.date }} · 阅读 {{ article.views }}</div>
        <div class="pn-content">
          <p v-for="(paragraph, index) in article.paragraphs" :key="index">{{ paragraph }}</p>
        </div>

        <!-- AI 解读：正文下方、相关推荐上方 -->
        <section class="pn-ai" :class="{expanded: aiOpen}">
          <button v-if="!aiOpen" class="pn-ai-entry" @click="openAi">
            <span class="pn-ai-icon">AI</span>
            <span class="pn-ai-entry-text">
              <strong>AI 解读这篇新闻</strong>
              <small>提取核心摘要与关键要点，仅依据当前新闻原文</small>
            </span>
            <svg viewBox="0 0 24 24" width="16" height="16"><path d="M9 6l6 6-6 6" stroke="currentColor" stroke-width="1.8" fill="none" stroke-linecap="round"/></svg>
          </button>

          <div v-else class="pn-ai-panel">
            <div class="pn-ai-head">
              <div class="pn-ai-title"><span class="pn-ai-icon small">AI</span> 本篇解读</div>
              <div class="pn-ai-head-actions">
                <button v-if="aiState==='loading'" class="pn-text-btn" @click="stopAi">停止</button>
                <button v-else class="pn-text-btn" @click="collapseAi">收起</button>
              </div>
            </div>

            <div v-if="aiState==='loading'" class="pn-ai-progress">
              <span class="pn-dot"></span> 正在阅读原文并整理要点…
            </div>

            <div v-if="aiState==='error'" class="pn-ai-error">
              生成失败，请稍后重试。
              <button class="pn-text-btn" @click="regenerateAi">重试</button>
            </div>

            <template v-else>
              <p class="pn-ai-summary">{{ aiSummary }}<span v-if="aiState==='loading'" class="pn-caret"></span></p>
              <div v-if="aiState==='done'" class="pn-ai-points">
                <div class="pn-ai-points-title">关键要点</div>
                <ol>
                  <li v-for="(point, index) in aiPoints" :key="index">{{ point }}</li>
                </ol>
              </div>
              <div v-if="aiState==='done'" class="pn-ai-actions">
                <button class="pn-text-btn" @click="copyAi">复制</button>
                <button class="pn-text-btn" @click="regenerateAi">重新生成</button>
                <span class="pn-ai-bound">仅依据新闻 #{{ newsId }} 原文</span>
              </div>
            </template>
          </div>
        </section>

        <section class="pn-related">
          <h2>相关推荐</h2>
          <div v-for="item in article.related" :key="item.id" class="pn-related-item">
            <div class="pn-related-title">{{ item.title }}</div>
            <div class="pn-related-meta">{{ item.date }}</div>
          </div>
        </section>
      </article>
    </main>
    <tab-bar v-if="isMobile" />
  </div>
</template>

<script setup>
import { computed, onBeforeUnmount, ref, watch } from 'vue';
import { useRoute } from 'vue-router';
import TabBar from '../components/TabBar.vue';

const route = useRoute();
const isMobile = ref(window.innerWidth < 760);
const onResize = () => { isMobile.value = window.innerWidth < 760; };
window.addEventListener('resize', onResize);

const articles = {
  102: {
    title: '新疆大石峡水利枢纽工程正式下闸蓄水', category: '科技 · 水利', author: '新华社',
    date: '2025-09-20', views: '1.2 万',
    paragraphs: [
      '2025 年 9 月 20 日，国家重大水利工程——新疆大石峡水利枢纽工程正式下闸蓄水。',
      '该工程位于新疆阿克苏地区库玛拉克河中下游，最大坝高 247 米，创造了混凝土面板砂砾石坝建设的世界纪录。工程于 2019 年 11 月全面动工，计划 2026 年全面完工，届时将极大提升区域水资源调控能力。',
    ],
    related: [
      { id: 115, title: '引汉济渭工程黄池沟配水枢纽正式通水', date: '2025-09-14' },
      { id: 112, title: '南水北调东线一期工程启动年度调水', date: '2025-09-15' },
    ],
    summary: '大石峡水利枢纽是国家重大水利工程，位于新疆阿克苏地区库玛拉克河中下游，2025 年 9 月 20 日正式下闸蓄水。工程最大坝高 247 米，创造了混凝土面板砂砾石坝建设的世界纪录，计划 2026 年全面完工。',
    points: [
      '工程于 2025 年 9 月 20 日正式下闸蓄水。',
      '最大坝高 247 米，创造混凝土面板砂砾石坝建设世界纪录。',
      '工程位于新疆阿克苏地区库玛拉克河中下游。',
      '2019 年 11 月全面动工，计划 2026 年全面完工。',
    ],
  },
  115: {
    title: '引汉济渭工程黄池沟配水枢纽正式通水', category: '科技 · 水利', author: '新华社',
    date: '2025-09-14', views: '8,600',
    paragraphs: [
      '2025 年 9 月 14 日，引汉济渭工程黄池沟配水枢纽正式通水。',
      '该枢纽是连接黄金峡水利枢纽与关中输水管道的控制性工程，通水后每年可向关中地区调水 15 亿立方米，受益人口超过 1400 万。',
    ],
    related: [{ id: 102, title: '新疆大石峡水利枢纽工程正式下闸蓄水', date: '2025-09-20' }],
    summary: '黄池沟配水枢纽是引汉济渭工程的控制性节点，2025 年 9 月 14 日正式通水，通水后每年可向关中地区调水 15 亿立方米。',
    points: ['2025 年 9 月 14 日正式通水。', '连接黄金峡水利枢纽与关中输水管道。', '每年可向关中地区调水 15 亿立方米。', '受益人口超过 1400 万。'],
  },
};
const newsId = computed(() => String(route.params.id || '102'));
const article = computed(() => articles[newsId.value] || articles['102']);
const cache = new Map();
const aiOpen = ref(false);
const aiState = ref('idle');
const aiSummary = ref('');
const aiPoints = ref([]);
let timer = null;
let fullSummary = '';
let fullPoints = [];

function reset() {
  if (timer) { clearInterval(timer); timer = null; }
  aiOpen.value = false; aiState.value = 'idle'; aiSummary.value = ''; aiPoints.value = [];
}
watch(newsId, () => {
  // 切换新闻必须清空旧解读，避免串用
  reset();
}, { immediate: true });

function openAi() {
  aiOpen.value = true;
  const cached = cache.get(newsId.value);
  if (cached) { aiState.value = 'done'; aiSummary.value = cached.summary; aiPoints.value = cached.points; return; }
  startAi();
}
function startAi() {
  const data = article.value;
  fullSummary = data.summary; fullPoints = data.points;
  aiSummary.value = ''; aiPoints.value = []; aiState.value = 'loading';
  const step = 4;
  timer = setInterval(() => {
    aiSummary.value = fullSummary.slice(0, aiSummary.value.length + step);
    if (aiSummary.value.length >= fullSummary.length) {
      clearInterval(timer); timer = null;
      aiState.value = 'done'; aiPoints.value = fullPoints;
      cache.set(newsId.value, { summary: fullSummary, points: fullPoints });
    }
  }, 16);
}
function stopAi() {
  if (timer) { clearInterval(timer); timer = null; }
  aiState.value = 'idle'; aiOpen.value = false;
}
function collapseAi() { aiOpen.value = false; }
function regenerateAi() {
  cache.delete(newsId.value);
  aiOpen.value = true;
  startAi();
}
async function copyAi() {
  const text = aiSummary.value + '\n' + (aiPoints.value || []).map((p, i) => `${i + 1}. ${p}`).join('\n');
  try { await navigator.clipboard.writeText(text); } catch (e) { /* 原型忽略 */ }
}
onBeforeUnmount(() => { window.removeEventListener('resize', onResize); if (timer) clearInterval(timer); });
</script>

<style scoped>
.pn-page{min-height:100vh;background:#fff;color:#1f2328;font-family:-apple-system,BlinkMacSystemFont,"Segoe UI",Helvetica,Arial,sans-serif}
.pn-topbar{position:sticky;top:0;z-index:5;display:flex;align-items:center;justify-content:space-between;padding:10px 14px;background:rgba(255,255,255,.94);backdrop-filter:blur(8px);border-bottom:1px solid #f1f1f2}
.pn-back{border:none;background:transparent;color:#3c4043;width:32px;height:32px;display:flex;align-items:center;justify-content:center;cursor:pointer}
.pn-topbar-title{font-size:14px;color:#3c4043}
.pn-topbar-space{width:32px}
.pn-scroll{padding:24px 16px 90px}
.pn-article{max-width:720px;margin:0 auto}
.pn-category{font-size:12px;color:#4f7ea8;letter-spacing:.04em;margin-bottom:10px}
.pn-article h1{font-size:26px;line-height:1.35;font-weight:600;margin:0 0 12px}
.pn-meta{font-size:12px;color:#9aa0a6;margin-bottom:24px}
.pn-content p{font-size:17px;line-height:1.9;color:#2b2f33;margin:0 0 18px}
.pn-ai{margin:30px 0 34px;border-top:1px solid #f1f1f2;padding-top:22px}
.pn-ai-entry{width:100%;display:flex;align-items:center;gap:12px;border:1px solid #e5e7eb;background:#fafafa;border-radius:14px;padding:14px 16px;cursor:pointer;text-align:left}
.pn-ai-entry:hover{border-color:#c9d3dd}
.pn-ai-icon{width:30px;height:30px;border-radius:9px;background:#1f2328;color:#fff;font-size:11px;display:flex;align-items:center;justify-content:center;font-weight:600;flex:0 0 30px}
.pn-ai-icon.small{width:22px;height:22px;border-radius:7px;font-size:9px;flex-basis:22px}
.pn-ai-entry-text{flex:1;display:flex;flex-direction:column;gap:3px}
.pn-ai-entry-text strong{font-size:14px;font-weight:600}
.pn-ai-entry-text small{font-size:12px;color:#8b9198}
.pn-ai-panel{border:1px solid #e7eaee;background:#fff;border-radius:16px;padding:18px 18px 14px;box-shadow:0 6px 24px rgba(31,35,40,.05)}
.pn-ai-head{display:flex;align-items:center;justify-content:space-between;margin-bottom:10px}
.pn-ai-title{display:flex;align-items:center;gap:8px;font-size:13px;font-weight:600;color:#3c4043}
.pn-ai-head-actions{display:flex;gap:6px}
.pn-text-btn{border:none;background:transparent;color:#4f7ea8;font-size:12px;cursor:pointer;padding:4px 6px;border-radius:6px}
.pn-text-btn:hover{background:#f3f6f9}
.pn-ai-progress{display:flex;align-items:center;gap:8px;font-size:12px;color:#8b9198;margin:6px 0 10px}
.pn-dot{width:7px;height:7px;border-radius:50%;background:#4f7ea8;animation:pulse 1.2s infinite}
@keyframes pulse{0%,100%{opacity:1}50%{opacity:.35}}
.pn-ai-summary{font-size:15px;line-height:1.8;color:#2b2f33;margin:0 0 12px}
.pn-caret{display:inline-block;width:2px;height:15px;background:#1f2328;margin-left:2px;vertical-align:-2px;animation:blink 1s steps(2) infinite}
@keyframes blink{50%{opacity:0}}
.pn-ai-points{border-top:1px solid #f1f1f2;padding-top:12px}
.pn-ai-points-title{font-size:12px;color:#8b9198;margin-bottom:8px}
.pn-ai-points ol{margin:0;padding-left:20px}
.pn-ai-points li{font-size:14px;line-height:1.8;color:#2b2f33;margin:4px 0}
.pn-ai-actions{display:flex;align-items:center;gap:4px;margin-top:12px;border-top:1px solid #f1f1f2;padding-top:10px}
.pn-ai-bound{margin-left:auto;font-size:11px;color:#a0a4aa}
.pn-ai-error{font-size:13px;color:#c0392b;display:flex;align-items:center;gap:8px}
.pn-related{margin-top:38px;border-top:1px solid #f1f1f2;padding-top:22px}
.pn-related h2{font-size:16px;font-weight:600;margin:0 0 14px}
.pn-related-item{padding:12px 0;border-bottom:1px solid #f4f4f5}
.pn-related-title{font-size:14px;line-height:1.6;color:#2b2f33;margin-bottom:4px}
.pn-related-meta{font-size:11px;color:#a0a4aa}
@media (max-width:759px){
  .pn-scroll{padding:18px 16px 80px}
  .pn-article h1{font-size:22px}
  .pn-content p{font-size:16px;line-height:1.85}
}
</style>
