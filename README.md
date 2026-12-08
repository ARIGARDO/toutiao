# 新闻资讯与 AI 助手

一个以新闻阅读和新闻问答为核心的项目：前端使用 Vue 3、Vite 和 Vant；后端使用 FastAPI、MySQL、Redis 和 Qdrant。AI 助手支持会话、多轮上下文、新闻检索、来源引用及受限工具调用。对整个新闻分类的逐条介绍可读取数据库中的对应分类；简要列表每页最多 50 条，详细原文摘录每页最多 10 条，支持继续查看下一页。

## 项目结构

```text
toutiao_frontend/       Vue 前端
toutiao_backend/        FastAPI 后端、模型适配、检索与 Agent
compose.local.yaml      本地 MySQL 和 Redis
compose.indexing.yaml   本地 Qdrant
scripts/                项目辅助脚本
```

`.env`、`.runtime/`、本地模型配置、模型文件、索引和 `docs/` 均不随仓库提供。新闻内容来自配置的数据库与索引，**不是实时新闻源**；能否回答某个时间的问题取决于实际数据覆盖范围。

## 环境要求

- Python 3.12、Node.js 22.12 或更高版本。
- Docker 及 Docker Compose；本地启动使用 MySQL 8.4、Redis 7 和 Qdrant 1.20。
- AI 问答还需要可访问的模型服务、嵌入模型、重排模型及已构建的新闻索引。模型和索引文件需要自行准备。

## 本地运行

以下命令在项目根目录执行。已有 `.env` 或数据库时，保留原文件和数据，不要重复复制覆盖。

### 1. 启动基础服务

```bash
cp .env.example .env
# 编辑根目录 .env，分别设置 MYSQL_ROOT_PASSWORD 和 MYSQL_PASSWORD

docker compose -p toutiao-local -f compose.local.yaml -f compose.indexing.yaml up -d
```

MySQL、Redis 和 Qdrant 分别监听本机 `3306`、`6379` 和 `16333`。Compose 中的 Qdrant 使用 `.runtime/qdrant-compose/`；如果已有索引存放在其他目录，需要使用原有服务或调整挂载，避免误认为新目录包含旧索引。

### 2. 配置并启动后端

```bash
cd toutiao_backend
cp .env.example .env
# 编辑 .env：DB_USER=toutiao，DB_PASSWORD 与根目录 MYSQL_PASSWORD 一致
python3.12 -m venv .venv
source .venv/bin/activate
pip install -r requirements-s06.txt
python init_db.py
python scripts/init_conversations.py
python -m uvicorn main:app --host 127.0.0.1 --port 8000
```

上述初始化只创建所需表结构，不会导入新闻。使用现有数据库前，请确认连接信息和原有表结构。若要使用 AI 问答，还需先完成下面的模型与索引配置，再重启后端。

### 3. 启动前端

```bash
cd toutiao_frontend
npm ci
npm run dev -- --host 127.0.0.1 --port 5173 --strictPort
```

打开 [http://127.0.0.1:5173](http://127.0.0.1:5173)。后端接口文档位于 [http://127.0.0.1:8000/docs](http://127.0.0.1:8000/docs)，可通过 `/health/live` 和 `/health/ready` 检查服务状态。

## AI 模型配置

正式会话读取 `toutiao_backend/config/llm_models.local.json`，该文件不提交。可从 `config/llm_models.example.json` 复制后修改：设置 `default_model`、模型 ID、协议、模型名、Base URL、凭据环境变量名和经过验证的能力。新会话使用默认模型；已有会话保留原模型。

示例配置中能力默认关闭，必须根据实际模型验证后设置。后端 `.env` 或进程环境应提供配置中的密钥变量，**配置文件只写变量名，不写密钥**。例如 Agnes 可使用其兼容 API 地址和独立密钥变量；本机 Ollama 可使用 `http://127.0.0.1:11434/v1`、本地模型名和非空占位密钥。模型需支持项目使用的流式、结构化输出；Agent 路径还需工具调用能力。

```bash
cd toutiao_backend
cp config/llm_models.example.json config/llm_models.local.json
# 编辑 llm_models.local.json 和后端 .env；不要提交真实密钥
.venv/bin/python scripts/llm_smoke.py --list
```

`--list` 不发起模型请求；需要真实请求时可运行 `python scripts/llm_smoke.py --live --mode stream`，并注意服务商计费。

## 新闻索引配置

AI 检索需要本地 `BAAI/bge-large-zh-v1.5` 嵌入模型、`BAAI/bge-reranker-base` 重排模型、各文件的 SHA-256 清单，以及 Qdrant 中与当前数据库和模型配置匹配的索引。项目启动时会校验清单；模型文件、清单和索引应来自可信来源并由部署者维护。

索引配置是一个 JSON 文件，字段示例：

```json
{
  "qdrant_url": "http://127.0.0.1:16333",
  "alias": "news_chunks",
  "version": "v1",
  "embedding_path": "/absolute/path/to/bge-large-zh-v1.5",
  "model_manifest": "/absolute/path/to/models-verified.json",
  "device": "auto"
}
```

清单为 JSON 数组，分别包含上述两个模型的 `model` 和 `sha256` 对象；`sha256` 将模型目录内的相对文件路径映射为对应的 SHA-256 值。嵌入模型的清单参与索引身份计算，重排模型文件在启动时校验。若使用旧数据的本地时间映射，可在索引配置中额外设置 `legacy_manifest`；应根据实际数据准备，不要沿用其他数据库的映射。

在后端 `.env` 中设置绝对路径：

```dotenv
AI_INDEX_CONFIG=/absolute/path/to/index.json
AI_RERANKER_PATH=/absolute/path/to/bge-reranker-base
```

首次准备好数据与模型后，可在 `toutiao_backend` 中运行：

```bash
python scripts/index_news.py init --config /absolute/path/to/index.json
python scripts/index_news.py build --config /absolute/path/to/index.json
```

`build` 会构建索引并切换相应别名；已有生产数据或索引时先核对配置。重启后端使环境变量生效。AI 问答使用登录后的 `/api/v1/ai` 会话接口；旧 `/api/ai` 接口已停用。

## 验证与开发

```bash
# 后端：在 toutiao_backend 中
PYTHONPATH=tests:. python -m unittest tests.test_query_understanding tests.test_agent_graph tests.test_search tests.test_temporal -q

# 前端：在 toutiao_frontend 中
node --test tests/answer-format.test.js tests/ai-stream.test.js
npm run build
```

浏览器测试及隔离数据库测试的依赖和运行方式见 `toutiao_frontend/tests/README.md`。AI 输出依赖新闻库、索引和模型，引用校验不等于对新闻事实进行独立核实；使用者应查看原文。

## 许可

[MIT License](LICENSE)
