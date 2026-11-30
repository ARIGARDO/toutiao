# 新闻资讯项目

Vue 前端位于 [`xwzx-news`](xwzx-news)，FastAPI 后端位于 [`toutiao_backend`](toutiao_backend)。本地 MySQL 和 Redis 由 `compose.local.yaml` 启动。

## 本地启动

需要 Docker Compose、Python 3.12 和 Node.js 22（22.12 或更新版本）。在项目根目录执行：

```bash
cp .env.example .env
# 编辑 .env，为 MySQL 管理员和应用账号设置各自的密码
docker compose -p toutiao-local -f compose.local.yaml up -d
```

在根目录开一个终端启动后端。把后端 `.env` 中的 `DB_USER` 改为 `toutiao`，将 `DB_PASSWORD` 填成根目录 `.env` 中的 `MYSQL_PASSWORD`。

```bash
cd toutiao_backend
cp .env.example .env
# 修改 DB_USER 和 DB_PASSWORD
python3.12 -m venv .venv
source .venv/bin/activate
python -m pip install -r requirements.txt
# 等待 MySQL 就绪后运行
python init_db.py
python -m uvicorn main:app --reload --host 127.0.0.1 --port 8000
```

另开终端，在项目根目录启动前端：

```bash
cd xwzx-news
npm ci
npm run dev -- --host 127.0.0.1 --port 5173 --strictPort
```

前端地址为 <http://127.0.0.1:5173>，接口文档为 <http://127.0.0.1:8000/docs>。

`init_db.py` 创建空表。若有现成的新闻 SQL，应按该 SQL 的表结构和导入要求初始化数据库。`.runtime/` 存放本地数据库文件、备份和日志。

AI 问答可在本地 `xwzx-news/.env.local` 中通过 `VITE_DASHSCOPE_API_KEY` 配置。Vite 会把这个值发给浏览器，仅用于个人本地开发。

## 接口一览

统一响应格式：

```json
{ "code": 200, "message": "success", "data": {} }
```

### 用户 `/api/user`

| 方法 | 路径 | 说明 | 认证 |
| --- | --- | --- | --- |
| POST | `/api/user/register` | 注册并返回 token | 否 |
| POST | `/api/user/login` | 登录并返回 token | 否 |
| GET | `/api/user/info` | 获取当前用户信息 | 是 |

错误响应示例：

```json
{ "code": 401, "message": "无效的令牌或令牌已过期", "data": null }
```

### 新闻 `/api/news`

| 方法 | 路径 | 说明 | 认证 |
| --- | --- | --- | --- |
| GET | `/api/news/categories` | 新闻分类列表 | 否 |
| GET | `/api/news/list?categoryId=1&page=1&pageSize=10` | 分类下新闻分页列表 | 否 |
| GET | `/api/news/detail?id=1` | 新闻详情（自动累加浏览量，返回相关推荐） | 否 |

其中 `/api/news/list` 返回 `list` / `total` / `hasMore`，便于移动端做上拉加载。

### 认证方式

登录后获取的 token 需放在请求头：

```
Authorization: <token>
```

token 有效期 7 天，存储于 `user_token` 表，过期后需重新登录。

## 设计说明

- **全局异常处理**：`register_exception_handlers` 按「子类在前、父类在后」的顺序注册 `HTTPException` → `IntegrityError` → `SQLAlchemyError` → `Exception`，业务异常与数据库异常分别映射为 4xx / 5xx。
- **密码安全**：入库前使用 bcrypt 哈希，明文密码不落库、不记录日志。
- **索引设计**：`username` / `phone` / `token` 建唯一索引，新闻表按 `category_id` 与 `publish_time` 建索引以支撑分类查询与时间排序。

## 开发规范

- 提交信息遵循 [Conventional Commits](https://www.conventionalcommits.org/zh-hans/v1.0.0/)：`feat:` / `fix:` / `refactor:` / `docs:` / `chore:` …
- 新增接口需同步更新 `test_main.http` 与本文档的接口清单。
- 数据库操作必须写在 `crud` 层，路由层不直接构造 SQL。

## 许可

[MIT License](LICENSE)
