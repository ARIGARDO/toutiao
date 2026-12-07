<template>
  <div class="app">
    <router-view v-slot="{ Component }">
      <template v-if="$route.meta.keepAlive">
        <keep-alive>
          <component :is="Component" />
        </keep-alive>
      </template>
      <template v-else>
        <component :is="Component" />
      </template>
    </router-view>
  </div>
</template>

<script setup>
import { onBeforeUnmount, onMounted } from 'vue'
import { useRoute, useRouter } from 'vue-router'
import { showToast } from 'vant'
import { useUserStore } from './store/user'

const route = useRoute()
const router = useRouter()
const userStore = useUserStore()

const onAuthExpired = () => userStore.notifyAuthExpired()
onMounted(async () => {
  window.addEventListener('auth-expired', onAuthExpired)
  const result = await userStore.restoreSession()
  if (result.expired) {
    showToast({ message: '登录已过期，请重新登录', position: 'bottom' })
    if (route.path.startsWith('/aichat') || route.path.startsWith('/news/detail')) {
      router.push('/login')
    }
  }
})
onBeforeUnmount(() => window.removeEventListener('auth-expired', onAuthExpired))
</script>

<style>
* {
  margin: 0;
  padding: 0;
  box-sizing: border-box;
}

html, body {
  font-family: -apple-system, BlinkMacSystemFont, 'Segoe UI', Roboto, Oxygen,
    Ubuntu, Cantarell, 'Open Sans', 'Helvetica Neue', sans-serif;
  -webkit-font-smoothing: antialiased;
  -moz-osx-font-smoothing: grayscale;
  font-size: 16px;
  background-color: #f7f8fa;
  color: #333;
  height: 100%;
  width: 100%;
}

.app {
  max-width: 750px;
  margin: 0 auto;
  height: 100%;
}

/* 移动端适配 */
@media screen and (max-width: 750px) {
  html {
    font-size: calc(100vw / 750 * 16);
  }
}
</style>
