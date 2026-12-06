# S05 浏览器测试

浏览器依赖仅用于开发测试：先在本目录运行 `npm ci`，再用 `npx playwright install chromium` 安装 Playwright 对应浏览器。默认使用独立无头 Chromium 配置，不读取本机私人浏览器资料。安装不可用时可显式设置 `CHROMIUM_EXECUTABLE_PATH` 指向受信任的兼容浏览器；不要将真实凭据写入测试。

- `node --test tests/ai-component.test.js tests/ai-stream.test.js`：组件逻辑模拟和 SSE 分帧，无浏览器。
- `npx playwright test tests/e2e/ai.spec.js --workers=1`：真实浏览器与本机受控 HTTP 模型响应，验证 DOM 安全、流和页面操作；不是实际模型验收。
- 后端隔离测试：在项目根目录运行 `toutiao_backend/.venv/bin/python toutiao_backend/tests/run_isolated_browser.py`。需要本机 MySQL、Redis、`.env` 中的测试 MySQL 管理凭据、空闲的 8000 端口和可用浏览器。它创建随机临时数据库，仅复制现有用户表结构、注册合成账户，使用随机 Redis 命名空间并在结束时清理；答案由受控服务生成，不调用模型。
- `tests/e2e/real-product.spec.js` 默认跳过，只有显式设置 `S05_REAL_E2E=1`、测试用户名密码、问题、追问和新闻 ID 且连接实际服务时才运行。仅对用户授权的数据和成本执行；模型调用具有实际费用。C65 以真实运行及当前逐轮断言为准。

测试失败时 Playwright 可能保存页面快照。真实新闻、会话及令牌不得提交或分享；真实产品测试应设置 `S05_PLAYWRIGHT_OUTPUT` 到权限受限的临时目录并在核查后清理，不应保存私人正文。
