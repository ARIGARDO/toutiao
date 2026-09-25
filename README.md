# toutiao_backend

基于 **FastAPI + SQLAlchemy 2.0（异步）+ MySQL** 的资讯类后端服务，提供用户认证与新闻内容读写能力。

## 技术栈

| 组件 | 版本 | 说明 |
| --- | --- | --- |
| Python | 3.12 | 运行环境 |
| FastAPI | 0.141.1 | Web 框架，自动生成 OpenAPI 文档 |
| SQLAlchemy | 2.1.0rc2 | ORM，使用 `asyncio` 扩展 |
| aiomysql | 0.3.2 | MySQL 异步驱动 |
| Pydantic | 2.13.5 | 数据校验与序列化 |
| Passlib + bcrypt | — | 密码哈希 |
| Uvicorn | 0.53.0 | ASGI 服务器 |

## 目录结构

```
toutiao_backend/
├── main.py                     # 应用入口：注册异常处理器、CORS、挂载路由
├── config/
│   └── db_conf.py              # 数据库引擎、会话工厂、get_db 依赖项
├── models/                     # ORM 模型（数据表映射）
│   ├── users.py                # User / UserToken
│   └── news.py                 # Category / News
├── schemas/                    # Pydantic 数据契约（请求 / 响应模型）
│   └── users.py
├── crud/                       # 数据访问层，封装数据库操作
│   ├── users.py
│   └── news.py
├── routers/                    # 路由层（接口定义）
│   ├── users.py                # /api/user
│   └── news.py                 # /api/news
├── utils/                      # 通用工具
│   ├── security.py             # 密码哈希与校验
│   ├── auth.py                 # Token → 当前用户依赖项
│   ├── response.py             # 统一响应封装
│   ├── exception.py            # 各类异常处理器实现
│   └── exception_handlers.py   # 全局异常处理器注册
├── test_main.http              # 接口调试样例（JetBrains HTTP Client）
├── requirements.txt            # 生产依赖清单
├── .env.example                # 环境变量模板
└── .gitignore
```

分层约定：`routers` 只负责参数校验与响应组装，不直接写 SQL；数据库操作一律下沉到 `crud`；表结构定义集中在 `models`。

## 快速开始

### 1. 准备环境

```bash
python -m venv .venv
# Windows
.venv\Scripts\activate
# macOS / Linux
source .venv/bin/activate

pip install -r requirements.txt
```

### 2. 配置数据库

复制环境变量模板并填入真实值：

```bash
cp .env.example .env
```

| 变量 | 默认值 | 说明 |
| --- | --- | --- |
| `DB_HOST` | `localhost` | 数据库主机 |
| `DB_PORT` | `3306` | 数据库端口 |
| `DB_USER` | `root` | 数据库账号 |
| `DB_PASSWORD` | 空 | 数据库密码 |
| `DB_NAME` | `news_app` | 数据库名 |
| `DB_CHARSET` | `utf8mb4` | 字符集 |
| `APP_DEBUG` | `True` | 是否输出 SQL 日志，生产环境务必设为 `False` |
| `APP_HOST` | `0.0.0.0` | 监听地址 |
| `APP_PORT` | `8000` | 监听端口 |

> `.env` 已被 `.gitignore` 忽略，切勿提交真实凭据到仓库。

创建数据库：

```sql
CREATE DATABASE news_app DEFAULT CHARACTER SET utf8mb4 COLLATE utf8mb4_general_ci;
```

数据表由 ORM 模型定义，可通过 `models.users.Base.metadata.create_all` / `models.news.Base.metadata.create_all` 生成。

### 3. 启动服务

```bash
uvicorn main:app --reload --host 0.0.0.0 --port 8000
```

- 交互式接口文档：http://127.0.0.1:8000/docs
- 备用文档：http://127.0.0.1:8000/redoc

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

## 待办

- [ ] 实现 `PUT /api/user/update` 更新用户资料（当前已注释占位）
- [ ] 新闻管理后台接口（新增 / 编辑 / 删除）
- [ ] 接入 Alembic 做数据库版本迁移
- [ ] 补充 pytest 单元测试
- [ ] 生产环境接入 Gunicorn / Docker 部署配置

## 许可

[MIT License](./LICENSE)
