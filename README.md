# Toutiao

### Advanced RAG & Agent-Powered News Intelligence Platform

基于 Advanced RAG 与单 Agent 的智能资讯平台。围绕新闻阅读与分析，将检索、证据引用、多轮记忆和受限工具调用接入同一全栈应用：既能回答基于新闻的事实问题，也能处理跨新闻比较、统计等多步骤任务。

![Python](https://img.shields.io/badge/Python-3.12-3776AB?logo=python&logoColor=white)
![Vue](https://img.shields.io/badge/Vue-3-4FC08D?logo=vuedotjs&logoColor=white)
![FastAPI](https://img.shields.io/badge/FastAPI-API-009688?logo=fastapi&logoColor=white)
![LangGraph](https://img.shields.io/badge/LangGraph-Agent-345?logo=langchain)
![Qdrant](https://img.shields.io/badge/Qdrant-Vector%20Search-DC244C)
![MySQL](https://img.shields.io/badge/MySQL-8.4-4479A1?logo=mysql&logoColor=white)
![Redis](https://img.shields.io/badge/Redis-7-DC382D?logo=redis&logoColor=white)
![Docker](https://img.shields.io/badge/Docker-Compose-2496ED?logo=docker&logoColor=white)

[核心特性](#features) · [系统架构](#system-architecture) · [RAG](#advanced-rag-pipeline) · [Agent](#agent-architecture) · [快速开始](#quick-start)

> 新闻来自自行准备的数据库和索引，并非实时新闻源；回答范围取决于数据覆盖。项目包含真实服务验证及自动化测试，但完整评估仍在推进，见 [Evaluation](#evaluation--benchmark)。

## Features

- **Advanced RAG**：新闻清洗和分块，Dense / BM25 混合召回、RRF 融合、重排与父文档上下文扩展。
- **Intelligent Agent**：Router 按所需能力选择 RAG、统计或 LangGraph 单 Agent；多步任务复用新闻检索、详情和受限统计工具。
- **Context Engineering**：对话持久化、滚动摘要和 Token 预算共同管理历史、证据与输出空间。
- **Trustworthy Generation**：回答关联证据与原文位置，校验引用；证据不足时返回相应状态。引用可追溯不等于事实已被独立核验。
- **Full-stack AI Application**：独立新闻问答、新闻详情 AI 解读、多轮会话、回答重生成与 SSE 流式交互。
- **Engineering Reliability**：索引任务队列、修订校验、请求幂等、租约与取消处理，结合 Redis 限流和自动化测试。

## Demo

| 场景 | 可体验的功能 |
| --- | --- |
| 新闻知识问答 | 基于新闻库回答，查看行内引用和来源 |
| 多步分析 | 查看跨新闻任务的工具执行过程和结果 |
| 多轮会话 | 延续上下文、查看历史、重新生成回答 |
| 新闻详情 | 在文章页面流式生成当前新闻解读 |

以下为本地运行截图，模型为千问 `qwen4-35b-a3b`；新闻数据来自本地示例库，并非实时新闻。

**新闻问答与来源**

![新闻问答及展开的参考来源](assets/demo/answer.png)

**跨新闻分析**（截图为工具执行后、回答生成中的状态）

![Agent 检索与读取新闻的过程](assets/demo/agent.png)

**新闻详情解读**

![新闻原文与 AI 解读](assets/demo/interpret.png)

## System Architecture

```mermaid
flowchart TB
    UI["Vue 前端：会话 / 新闻详情"] -->|"HTTP / SSE"| API["FastAPI：会话与 AI API"]
    API --> AI["AI 服务：上下文 / 引用 / 流式"]
    AI --> Router["Router：能力路由"]
    Router --> RAG["RAG 检索与生成"]
    Router --> Agent["LangGraph 单 Agent"]
    Router --> Stats["统计 / 分类目录服务"]
    Agent -->|"检索 / 详情 / 统计工具"| RAG
    Agent --> Stats
    RAG --> Qdrant[("Qdrant")]
    RAG --> Local["Embedding / Reranker"]
    AI --> LLM["模型供应商接口"]
    Agent --> LLM
    API --> MySQL[("MySQL")]
    API --> Redis[("Redis")]
    RAG --> MySQL
    Stats --> MySQL
    Worker["索引 Worker"] --> MySQL
    Worker --> Local
    Worker --> Qdrant
```

Agent 的详情工具读取业务数据；上图将工具调用简化为 RAG 与统计两个入口。前端通过 Fetch 消费 POST SSE，模型和本地检索服务的可用性取决于部署配置。

## Advanced RAG Pipeline

```mermaid
flowchart TB
    subgraph Index["离线 / 增量索引"]
        News["MySQL 新闻"] --> Clean["清洗与切分"]
        Clean --> Embed["BGE Embedding"]
        Embed --> Store[("Qdrant 索引")]
    end
    subgraph Online["在线检索与回答"]
        Query["问题与范围"] --> Analyze["条件提取 / 按需改写"]
        Analyze --> Recall["Dense + BM25"]
        Store --> Recall
        Recall --> Rank["RRF 融合 / Reranker"]
        Rank --> Context["修订校验 / 上下文扩展"]
        Context --> Answer["生成回答 / 引用校验"]
    end
    News --> Context
```

- **索引**：新闻正文经清洗并按段落、句子等边界优先切分，标题与片段一起编码；BGE-large-zh-v1.5 向量与稀疏检索信息写入 Qdrant。索引身份包含模型文件校验和切分等配置，避免不同配置混用。
- **召回与重排**：支持 Dense、BM25、Hybrid、Hybrid + Rerank；默认混合策略分别召回最多 30 条，RRF 融合最多 20 条，再用 bge-reranker-base 重排，默认返回最多 5 条。某一分支或重排不可用时有相应降级，结果不等同于完整混合检索。
- **查询与时间**：按需改写和提取结构化条件，并保留原始查询回退；发布时间过滤使用北京时间语义。时间覆盖不足时明确提示。
- **上下文与证据**：先检索片段，再按预算扩展短新闻全文或长新闻相邻片段；读取当前原文并校验来源修订，降低旧索引与原文不一致的风险。

## Agent Architecture

```mermaid
flowchart TB
    Input["用户问题"] --> Route["Router：规则与模型判断"]
    Route -->|"事实问答"| RAG["RAG"]
    Route -->|"确定性统计"| Stats["统计服务"]
    Route -->|"多步任务"| Decide["Agent：决策"]
    Decide -->|"调用工具"| Tools["检索 / 详情 / 统计"]
    Tools --> Observe["结果与证据反馈"]
    Observe -->|"可继续"| Decide
    Decide -->|"完成 / 预算 / 异常"| Final["综合结果并回答"]
    RAG -->|"自动模式下符合条件的证据缺口，最多一次"| Decide
```

Router 依据任务所需能力分流：普通事实问题走 RAG，确定性统计走统计服务，跨新闻或需要多步工具的任务进入单 Agent；特定分类目录请求也有专门处理路径。规则与结构化模型判断共同参与路由，模型判断失败时回退；路由是启发式机制，不能保证识别所有复合问题。

Agent 使用 LangGraph 的 `decide → act → answer` 状态循环，工具返回的证据和统计结果供后续决策及最终回答使用。任务预算限制决策次数、工具与检索调用、时间和 Token；重复调用、连续工具失败、取消等有终止处理。自动模式下，仅在证据不足且存在可行补查方向时允许一次 RAG 到 Agent 的受控升级。工具范围和参数由后端约束；异常或证据不足时返回错误、部分回答或不足状态，而非保证每次完成。

## Context & Memory Management

- 会话、原始消息、回答版本与引用快照存入 MySQL；重新生成保留版本，历史引用关联对应回答。
- 历史超出预算时，压缩较早对话并优先保留最近轮次；摘要生成失败时回退到近期消息窗口。摘要提交前检查会话修订，防止过期写入。
- 为系统提示、当前问题、历史、证据、安全余量和输出分配预算；历史默认上限 1536，摘要最多 512。当前保守计数为估算值，不能当作供应商精确 Token 用量。
- 历史内容用于指代消解而非事实来源；提示词将历史及检索文本视为不可信输入。实际回答仍需结合原文核查。

## Engineering Highlights

| 问题 | 方案与价值 |
| --- | --- |
| 新闻更新后索引可能过期 | 索引任务队列、重试与对账，配合来源修订校验和版本化索引，支持增量处理及恢复。 |
| 重复请求或进程中断 | 会话请求采用幂等键、租约和状态管理；回答版本与请求完成状态关联，减少重复执行和状态不一致。 |
| 长对话超出上下文 | 预算分配、滚动摘要和动态裁剪限制输入规模；摘要失败时保留近期对话继续处理。 |
| 无依据或过期引用 | 证据标识、来源快照及确定性引用校验支持追溯；不足时允许部分回答或拒答，不能替代事实核查。 |
| 工具与模型调用失败 | 限制工具范围、参数、调用预算和循环次数；提供降级、错误和取消终态。 |
| 流式输出与持久化协调 | POST SSE 传递增量、来源和终态；服务端管理请求租约、取消与回答版本。 |

## Evaluation & Benchmark

现有代码包含检索指标计算、评估执行器、Agent 任务评估及单元 / 集成 / 浏览器测试；不同测试使用真实服务或受控替身，不能互相替代。[评估工具说明](toutiao_backend/evaluation/README.md) · [浏览器测试说明](toutiao_frontend/tests/README.md)

| 历史记录 | 环境与方法 | 结果及限制 |
| --- | --- | --- |
| 千问兼容性与产品冒烟（2026-12-08） | `qwen4-35b-a3b`，真实模型接口及本地 FastAPI、MySQL、Qdrant、浏览器 | 人工合成提示的流式、结构化输出、工具调用各通过 1 次；新闻事实问答显示来源，跨新闻任务调用检索和详情工具并生成回答，新闻详情生成解读。样本很小，未衡量准确率、引用支持度或并发性能。 |
| Agent 小样本对比（2026-12-07） | 15 道共同题目，Agnes 3.0 Flash，同一新闻语料与预算配置，按任务目标判定 | Advanced RAG 11/15；无 Router ReAct 9/15；Router + ReAct 12/15。样本小、任务分布有限，不代表统计显著或普遍优势。 |
| 真实产品冒烟（2026-12-07） | FastAPI、MySQL、Qdrant、Agnes 3.0 Flash，通过 HTTP / SSE | 覆盖 RAG、跨新闻 Agent、统计、取消与 RAG 重生成；部分 Agent 重生成尝试遇供应商 429。单次冒烟不代表并发或长稳能力。 |

2026-12-09 在 403 篇新闻索引上复测四种检索策略：人工核验测试集共 25 题，其中 23 题有标注正例。Hybrid 的 MRR@5 / NDCG@5 为 **1.000 / 0.997**，Hybrid + Rerank 为 **0.978 / 0.975**。每题每策略热态测量一次，标签稀疏且未标注结果按零计分，不能代表完整语料召回或生产准确率。

同日使用千问 `qwen4-35b-a3b` 重跑 40 题三方案对照，受保守费用预留约束，分别尝试 26、26、27 题，历史启发式自动判成功 21、19、16 题；未执行题和失败均保留。该批次未完成，不能将部分结果当作完整成功率，也不能与上方 Agnes 历史结果直接合并。[实验报告、原始记录和复现说明](toutiao_backend/evaluation/benchmark_20261209/STAGE3.md)。

上述历史本地验收材料未全部随仓库公开；数据集、模型配置与运行环境变化都会影响结果。更系统的检索质量、引用支持度和端到端性能仍需补测。

2026-12-08 另运行后端模型配置、查询理解、Agent 图、检索和时间处理测试（42 项通过），前端回答格式与流解析测试（7 项通过），前端生产构建通过。以上自动化测试使用受控输入，不等同于真实模型质量评估。

## Technology Stack

| 类别 | 技术 |
| --- | --- |
| Frontend | Vue 3、Vite、Pinia、Vant、Fetch SSE |
| Backend | Python、FastAPI、SQLAlchemy、Pydantic |
| LLM & Agent | LangChain 模型适配、LangGraph、单 Agent / Bounded ReAct |
| Retrieval & Embedding | Qdrant、BGE-large-zh-v1.5、bge-reranker-base、BM25、RRF |
| Database & Cache | MySQL、Redis |
| Infrastructure | Docker Compose、索引 Worker |
| Testing | unittest、Node test、Playwright；检索评估工具 |

## Project Structure

```text
toutiao/
├── toutiao_frontend/
│   ├── src/views/              # AI 会话与新闻页面
│   ├── src/services/           # AI API 与流式处理
│   └── tests/                  # 组件及浏览器测试
├── toutiao_backend/
│   ├── main.py                 # FastAPI 入口
│   ├── routers/                # HTTP / SSE 接口
│   ├── services/agent/         # 路由、状态图、工具、预算
│   ├── services/rag/           # 检索、上下文、生成、引用
│   ├── services/indexing/      # 数据源、任务队列、索引
│   ├── services/chat/          # 请求、流式、限流、运行时
│   ├── services/llm.py         # 模型适配
│   ├── services/memory.py      # 对话摘要与记忆
│   ├── evaluation/             # 离线评估工具
│   ├── scripts/                # 初始化、索引和评估入口
│   └── tests/                  # 后端自动化测试
├── compose.local.yaml          # MySQL、Redis
├── compose.indexing.yaml       # Qdrant
└── compose.s05.yaml            # 可选后端容器覆盖配置
```

## Quick Start

### 环境要求

- Python 3.12、Node.js 22.12 或更高版本、Docker 和 Docker Compose。
- 自行准备合法可用的新闻数据、本地 Embedding / Reranker 模型文件及其 SHA-256 清单。
- AI 问答需要可访问的模型服务。Agent 还要求模型具备已验证的工具调用能力。
- 示例命令面向本机开发；`.env`、本地模型配置、模型和索引不随仓库提供。已有配置或数据时不要覆盖。

### 1. 克隆并启动基础服务

```bash
git clone https://github.com/ARIGARDO/toutiao.git
cd toutiao
cp .env.example .env
# 编辑 .env，设置 MYSQL_ROOT_PASSWORD 和 MYSQL_PASSWORD
# 下列操作使用 .runtime 下的持久化目录；已有数据时先核对挂载
docker compose -p toutiao-local -f compose.local.yaml -f compose.indexing.yaml up -d
```

MySQL、Redis、Qdrant 分别绑定本机端口 `3306`、`6379`、`16333`。Qdrant 使用 `.runtime/qdrant-compose/`，新的空目录不包含其他实例的旧索引。

### 2. 安装并配置后端

```bash
cd toutiao_backend
cp .env.example .env
# 编辑 .env：DB_USER=toutiao，DB_PASSWORD 与根目录 MYSQL_PASSWORD 一致
python3.12 -m venv .venv
source .venv/bin/activate
pip install -r requirements-s06.txt
python init_db.py
python scripts/init_conversations.py
```

初始化创建表结构，不导入新闻。请自行准备与现有表结构兼容的新闻数据；项目不会自动获取实时新闻。使用已有数据库时先核对连接和表结构。项目也提供 JSON 新闻导入入口：先准备已有分类和符合 [导入模型](toutiao_backend/services/indexing/importer.py) 的数据，再在索引初始化后运行 `python scripts/index_news.py import --config /absolute/path/to/index.json --input /absolute/path/to/news.json` 进行回滚验证；确认后加 `--apply` 写入。该入口只新增，不覆盖已有 ID。

### 3. 配置模型与新闻索引

```bash
# 在 toutiao_backend 中
cp config/llm_models.example.json config/llm_models.local.json
cp config/index.example.json config/index.local.json
# 编辑模型 ID、协议、模型名、Base URL、密钥环境变量名及已验证的能力
python scripts/llm_smoke.py --list
```

正式会话使用 `LLM_CONFIG_PATH` 指向的配置；示例中的能力默认关闭，须依据供应商实际能力配置流式、结构化输出和工具调用。密钥放入后端 `.env` 或进程环境，配置 JSON 只填写环境变量名。OpenAI 兼容服务与 Anthropic 的适配以实际配置及供应商能力为准；本机 Ollama 可配置兼容地址 `http://127.0.0.1:11434/v1`，但模型能力需要自行验证。`--list` 不发起模型调用。

准备索引配置 JSON，例如 `/absolute/path/to/index.json`：

```json
{
  "qdrant_url": "http://127.0.0.1:16333",
  "alias": "news_chunks",
  "version": "v1",
  "embedding_path": "/absolute/path/to/bge-large-zh-v1.5",
  "reranker_path": "/absolute/path/to/bge-reranker-base",
  "model_manifest": "/absolute/path/to/models-verified.json",
  "device": "auto"
}
```

清单是 JSON 数组，包含 `BAAI/bge-large-zh-v1.5` 和 `BAAI/bge-reranker-base` 两个 `model` 项，各项 `sha256` 对象将模型目录内相对路径映射到对应文件的 SHA-256。模型、清单和索引均由部署者维护；如需旧数据本地时间映射，按实际数据提供可选 `legacy_manifest`。

在后端 `.env` 中设置：

```dotenv
AI_INDEX_CONFIG=/absolute/path/to/index.json
```

准备好数据和模型后，在 `toutiao_backend` 中执行：

```bash
python scripts/index_news.py init --config /absolute/path/to/index.json
python scripts/index_news.py build --config /absolute/path/to/index.json
# 需要处理增量索引时，在独立终端启用环境后运行：
python scripts/index_news.py worker --config /absolute/path/to/index.json
```

`build` 会构建索引并切换别名；对已有数据或索引操作前先核对目标。数据库的增量更新需通过项目支持的索引任务机制或对账纳入队列，直接修改数据库不会自动保证索引同步。

### 4. 启动应用

```bash
# toutiao_backend，已激活虚拟环境
python -m uvicorn main:app --host 127.0.0.1 --port 8000
```

另开终端：

```bash
cd toutiao_frontend
npm ci
npm run dev -- --host 127.0.0.1 --port 5173 --strictPort
```

访问 [http://127.0.0.1:5173](http://127.0.0.1:5173)；API 文档为 [http://127.0.0.1:8000/docs](http://127.0.0.1:8000/docs)，健康检查为 `/health/live` 和 `/health/ready`。AI 会话使用登录后的 `/api/v1/ai`，旧 `/api/ai` 已停用。

### 可选：后端 Docker Compose

`compose.s05.yaml` 提供 MySQL、Redis、Qdrant 和后端容器的覆盖配置，前端仍按上方方式启动。配置要求 `S05_INDEX_CONFIG_DIR`、`S05_MODELS_DIR` 及根目录 MySQL 密码，模型密钥由所选模型的环境变量指定；检查挂载目录内 `index.json`、`llm_models.json` 的路径、模型文件与凭据变量名均适合容器，再运行：

```bash
docker compose -p toutiao-local -f compose.local.yaml -f compose.s05.yaml up -d --build
```

该覆盖配置将模型目录映射为 `/models`，配置目录映射为 `/ai-config`；容器访问 Qdrant 应使用服务地址 `http://qdrant:6333`。后端容器通过 `MODEL_ENV_FILE` 指定的文件读取模型凭据，默认 `toutiao_backend/.env`；容器服务的数据库及配置路径由 Compose 明确覆盖。不要提交配置或密钥。部署前应检查供应商配置与镜像依赖。

### 模型切换与旧配置迁移

- `LLM_CONFIG_PATH` 指向 LLM 注册表。`default_model` 设置新会话默认模型；`models` 按模型 ID 注册协议、服务地址、密钥环境变量名、输出上限和能力声明。前端可为新会话选择已验证模型；现有会话保留原模型。未声明工具能力的模型会显示提示，不能执行 Agent 工具调用。
- 本机 Ollama 可参考 [未验证模板](toutiao_backend/config/llm_models.ollama.example.json)，使用 `protocol: "openai"`、`base_url: "http://127.0.0.1:11434/v1"`，模型名填写 `ollama list` 中的名称，`api_key_env` 可指向 `.env` 中的 `OLLAMA_API_KEY=ollama` 占位值。Docker Desktop 容器访问宿主机时改用 `http://host.docker.internal:11434/v1`，还需确保宿主机 Ollama 实际监听并允许容器连接。HTTP 仅允许回环地址及 Docker Desktop 的 `host.docker.internal`；其他地址须使用 HTTPS。远程服务填写对应 HTTPS 地址及凭据变量，OpenAI 兼容与 Anthropic 协议共用现有适配器。任何能力均须先实际验证再开启；正式会话要求已验证的流式及结构化输出能力，模板默认关闭，因此不会直接出现在模型列表中。
- 新增 `reranker_path` 到既有索引 JSON，值与旧 `AI_RERANKER_PATH` 相同。旧变量或脚本 `--reranker-path` 暂可使用并提示迁移；两者与 JSON 冲突时拒绝启动。删除旧变量前请核对本地和容器配置。只迁移路径不改变索引身份；变更 Embedding、切分规则或身份相关清单需按索引版本机制重新构建，Reranker 文件仍须匹配 SHA-256 清单。
- 旧 `AI_PROVIDER`、`OLLAMA_MODEL`、`DASHSCOPE_BASE_URL`、`DASHSCOPE_MODEL` 属于已移除的旧 `/api/ai` 接入方式，不影响正式 `/api/v1/ai`；迁移时在 JSON 中显式配置模型。旧密钥可保持原环境变量名，也可将凭据安全转移至大写名称并同步修改 `api_key_env`，不要输出或提交密钥。
- 进程环境优先于后端 `.env`。`LLM_CONFIG_PATH`、`AI_INDEX_CONFIG` 的相对路径以 `toutiao_backend/` 为基准；索引 JSON 内的模型、清单路径建议使用绝对路径，容器内须使用挂载后的路径。本地与容器可分别使用内容结构相同、路径不同的 JSON。
- 迁移后重启后端；`python scripts/llm_smoke.py --list` 只检查配置，真实探测需要明确选择模式并可能产生费用。评估脚本的计价参数必须与所选模型实际价格核对，不能将历史估算当作账单。

## 验证与开发

```bash
# toutiao_backend：不依赖真实模型的部分测试
PYTHONPATH=tests:. python -m unittest tests.test_query_understanding tests.test_agent_graph tests.test_search tests.test_temporal -q

# toutiao_frontend
node --test tests/answer-format.test.js tests/ai-stream.test.js
npm run build
```

其他测试可能需要浏览器、隔离数据库、模型或额外配置；运行真实模型会产生外部调用和可能的费用，参见 [浏览器测试说明](toutiao_frontend/tests/README.md)。

## Roadmap

- **已实现**：新闻索引、混合检索和引用；会话与 SSE；单 Agent 路由、工具调用和预算约束。
- **持续验证与完善**：补齐受限流影响的 Agent 对比评估，复测复杂复合问题、引用支持度和真实端到端流程。
- **后续规划**：按现有阶段计划探索任务检查点与恢复、人工介入，以及只读 MCP 扩展；不代表当前已实现。

## License

[MIT License](LICENSE)
