<template>
  <div class="proto-home">
    <div class="proto-card">
      <div class="badge">UI/UX 原型 · 本地模拟数据</div>
      <h1>AI 新闻助手 · 体验重构原型</h1>
      <p>本页为可交互原型，不调用真实模型。用于确认视觉与交互后再接入正式接口。</p>
      <div class="links">
        <router-link class="proto-link" to="/prototype/ai">
          <strong>独立 AI 问答</strong><span>极简聊天界面、历史会话、Agent 执行状态</span>
        </router-link>
        <router-link class="proto-link" to="/prototype/news/102">
          <strong>新闻详情 · 原地 AI 解读</strong><span>正文下方展开摘要与关键要点</span>
        </router-link>
      </div>
    </div>
  </div>
</template>

<style scoped>
.proto-home{min-height:100vh;background:#fff;display:flex;align-items:center;justify-content:center;padding:24px;box-sizing:border-box}
.proto-card{max-width:720px;width:100%}
.badge{display:inline-block;font-size:12px;color:#4b6b8a;background:#eef3f8;border-radius:999px;padding:4px 10px;margin-bottom:16px}
h1{font-size:28px;line-height:1.3;color:#1f2328;margin:0 0 12px}
p{color:#6b7280;line-height:1.7;margin:0 0 28px}
.links{display:grid;gap:14px}
.proto-link{display:block;border:1px solid #e5e7eb;border-radius:14px;padding:20px;text-decoration:none;color:#1f2328;transition:border-color .15s}
.proto-link:hover{border-color:#9db7cf}
.proto-link strong{display:block;font-size:16px;margin-bottom:6px}
.proto-link span{color:#6b7280;font-size:13px}
</style>
