import { defineConfig } from '@playwright/test';
export default defineConfig({testDir:'./tests/e2e',timeout:30000,
  outputDir:process.env.S05_PLAYWRIGHT_OUTPUT || './test-results',use:{headless:true,
  launchOptions:process.env.CHROMIUM_EXECUTABLE_PATH ? {executablePath:process.env.CHROMIUM_EXECUTABLE_PATH} : {}},reporter:'list',
  webServer:{command:'npm run dev -- --host 127.0.0.1',url:'http://127.0.0.1:5173',reuseExistingServer:true,timeout:30000}});
