# 第二阶段：真实检索和 Agent 实验（2026-12-09）

> 第三阶段已复用原评分器并进行了部分千问评估；最新状态见 [STAGE3.md](STAGE3.md)。

## 环境和数据核查

- MySQL、Redis 和 Qdrant 容器在运行。默认沙箱不能访问本地端口或 Docker socket；通过经批准的权限执行只读检查。Redis PING 成功。业务库 `news_app` 有 403 条新闻，Qdrant 活动别名 `news_chunks` 指向 `news_chunks_v20261203_2`，该 collection 有 403 个点。
- 扫描全部 403 点：全部通过现行来源修订与索引状态校验，403 篇新闻各有至少一个有效点，缺失 0。该检查不能证明新闻文本、标签或语义覆盖完整（`stage2-index-audit.json`）。
- 7 题人工核验数据 `docs/s05/frozen-first-batch.jsonl`，SHA-256 `43ce4000d1ce6be496b169ba145124158e7ffe7b0ff6740b0da02a11bcd10741`，题集的 7 个标注点在当前索引均存在且修订有效。相关性标签每题只有一个正例，其他新闻并未系统标注；按未标注为零计算的指标仅反映找到这一人工标注目标，不是完整相关文档判断。题集仅 7 题，类别和难度覆盖不足。标注及依据为本地私有资料，不随仓库公开；报告不重新披露正文。
- BGE embedding 和 reranker 均已实际加载并运行于 MPS，未发生 CPU fallback；Python 3.12.13，torch、transformers、qdrant-client 可用。Qwen 配置 ID 为 `qwen-bailian`，供应商模型 `qwen4-35b-a3b`；本阶段未实际调用模型，在线可用性未验证。
- 40 题 Agent 冻结集 SHA-256 `f3db381666e34c79116a144f7d75a9b93f4577ed372efe6f50dbd592275f709d`，记录为 40 题 verified（11 开发 / 29 测试）。隔离评估库也有 403 条新闻，7 个检索标注点有效；其浏览量总计 3,421,499，业务库为 3,421,564，故方案间应固定评估库，尤其统计题不能和不同库结果混用。

## 真实检索实验设计

在原始业务库与活动索引上只读运行项目 `SearchCoordinator` 和 `RetrievalService`，固定语料、原始查询、时间参照、top_k=5 和索引版本，关闭查询改写，不接入 LLM。每题每策略各预热一次；随后 30 轮每轮按顺序循环选择 7 题之一、四策略顺序轮转，各策略 30 次测量，单线程顺序执行。每条保留状态、策略、降级警告、排名、新闻/证据 ID、阶段耗时及单题指标，不保存正文。质量按每题首个测量结果等权计算（7 题），延迟按全部 30 次统计；不同题在 30 次中出现 4 或 5 次，延迟并非均匀完整因子设计，排名波动单独说明。P95 用最近秩法。上下文扩展单独计时，不包含在检索总延迟里；查询编码包含在 Dense 阶段，阶段可能包含 I/O、验证或锁等待，不能直接相加推断因果。

原始数据 `stage2-retrieval.jsonl`（含 28 次预热及 120 次正式测量）、聚合 `stage2-retrieval-summary.json`；日志 `stage2-retrieval-console.txt`。先前逐题全重复方案在启动后人为中止以调整为每策略总计 30 次，未混入正式结果：`stage2-retrieval-interrupted.jsonl`、`stage2-retrieval-interrupted.txt`。所有最终正式测量都返回 ok，未触发降级，上下文扩展未报错。

## 四方案结果

| 方案 | Recall@5 | MRR@5 | NDCG@5 | Hit Rate@5 | 平均 ms | P50 ms | P95 ms | 失败 / 降级 |
|---|---:|---:|---:|---:|---:|---:|---:|---:|
| Dense | 1.000 | 1.000 | 1.000 | 1.000 | 185.92 | 164.09 | 262.20 | 0 / 0 |
| BM25 | 1.000 | 1.000 | 1.000 | 1.000 | 137.54 | 114.70 | 216.56 | 0 / 0 |
| Hybrid | 1.000 | 1.000 | 1.000 | 1.000 | 179.47 | 152.18 | 254.72 | 0 / 0 |
| Hybrid + Rerank | 1.000 | 1.000 | 1.000 | 1.000 | 412.47 | 398.65 | 487.03 | 0 / 0 |

所有 7 道题的唯一已标注正例均在首位；这组小样本明显存在天花板效应，无法判断排序策略的总体优劣，也不能据此声称 100% 全语料召回或普适准确率。原评分对新闻 ID 去重后截取前 5；Recall 分母仅为已标注正例数，MRR 用首个正例倒数，NDCG 使用 `2^grade−1`，无正例不计质量均值。不存在失败条目被当作成功的情况。

### 阶段耗时（30 次中位数，ms）

| 方案 | 查询编码 | Dense 召回（含编码） | BM25 | RRF 融合 | 重排 | 时间覆盖检查 | 上下文扩展 |
|---|---:|---:|---:|---:|---:|---:|---:|
| Dense | 32.7 | 44.2 | — | — | — | 100.1 | 11.1 |
| BM25 | — | — | 8.8 | — | — | 92.1 | 9.2 |
| Hybrid | 36.5 | 47.0 | 8.9 | 4.2 | — | 80.2 | 9.9 |
| Hybrid + Rerank | 31.8 | 43.1 | 9.2 | 4.4 | 210.5 | 96.6 | 14.9 |

实际阶段还包括前后来源修订验证、调度等；完整指标含平均、P50 和 P95 见 JSON。当前协调器每次覆盖检查扫描并验证索引，所测 P50 约 80–100 ms；是否适合缓存取决于更新/一致性设计，需要单独 profile 与设计评审。Hybrid 的 P50 重排 210.5 ms 是该样本中明显成本；不能外推其他硬件、语料和负载。

### Reranker 消融

按相同轮次/问题配对：在 30/30 次中重排改变了前五新闻列表，但 7/7 题已标注目标均保持第 1，MRR、NDCG 差均为 0；没有发现已标注目标升降的案例。其他排名项没有完整人工相关性标签，无法判断重排是否改善或伤害它们。重排方案相对 Hybrid 的配对总延迟增加均值 233.00 ms、中位数 235.34 ms、P95 325.96 ms。每题多次测量中 BM25、Hybrid、Hybrid+Rerank 的前五完整列表分别有 4、6、4 个题目出现变化；目标排名未变。可能存在同分排序等因素，但本次未定位根因，不能将这当作确定性稳定性保证。

首次 `open_search` 初始化 3.883 秒（模型懒加载），首个策略恰为 Hybrid+Rerank，其第一次检索 3.904 秒、包含首次模型加载与推理；其他策略的首次请求发生在模型已加载之后，不是独立冷启动。无法以这次数据比较各策略独立冷启动；热态延迟如上。

## Agent：授权与实际执行状态

用户已授权新增最多 450 次、总费用不超过 0.50 美元，指定千问。配置为 `qwen4-35b-a3b`。根据 [千问平台模型定价](https://platform.qianwenai.com/docs/models/qwen4-35b-a3b)，非缓存输入和输出分别为每百万 token 0.4 元与 2.4 元（实际账单/折扣以账户为准）。参考 [2026-12-08 汇率](https://waverate.app/rates/usd-cny) 1 美元约 6.6592 元，0.50 美元约 3.33 元；计划以 3.2 元作为较保守的共享预留上限。按每次 8192 输入、2048 输出 token，预留每次 0.008192 元；380 次预留 3.11296 元（约 0.467 美元），450 次预留 3.6864 元，超过该上限。故即使用户允许 450 次，按此保守预留也最多约 390 次，不能保证完整跑完；计数估计与实际账单不同，未知 usage 应停止。

已审计现有 `scripts/run_agent_eval.py`：它在导入时立即执行 CLI、会更新已有评估用户的 token、按方法使用各自账本，且仅在整个批次完成时写出逐题结果。`fact_hit` 对数字采用宽松包含匹配，属于历史启发式而非人工事实核验。新评估需要唯一测试用户、统一总预算、逐题落盘和人工审阅；这些问题不能通过事后改变成功标准掩盖。

实际尝试中，第一版试验 runner 因导入现有脚本触发 argparse 而在创建账本或模型调用前退出，见 `agent-live-console.txt`（该日志在本地保留，忽略提交）。随后拟修复启动时，自动审批拒绝，理由是复制评分函数可能改变评价标准并同时启动付费模型调用。**本阶段实际千问调用 0 次、费用 0；完整 40 题三方案没有新结果。** `stage2_agent.py` 是未完成的草稿，仍会因该导入问题退出，不是可交付的正式执行器，不得运行或据此确认标准一致。用户授权调用不等于自动审批已通过。需先独立验证原评分逻辑的复用和成本保护，再解决自动审批阻塞；不能把历史 15 题结果当成新千问结果。

## 复现

在项目根目录，要求本地已有对应数据、模型、配置和三个运行中的服务；使用只读数据库账号、确认索引未变，输出文件必须不存在。下面命令不调用 LLM、不创建或重建索引。环境限制本机端口时在自己的终端执行：

```bash
cd toutiao_backend
APP_DEBUG=False .venv/bin/python evaluation/benchmark_20261209/stage2_preflight.py
APP_DEBUG=False .venv/bin/python evaluation/benchmark_20261209/stage2_index_audit.py
APP_DEBUG=False .venv/bin/python evaluation/benchmark_20261209/stage2_retrieval.py --output /tmp/toutiao-stage2-retrieval-new.jsonl --repeats 30 --warmups 1
.venv/bin/python evaluation/benchmark_20261209/stage2_summarize.py /tmp/toutiao-stage2-retrieval-new.jsonl
```

需先核对 `docs/s02/real-index-config-v2.json` 和本机路径，不能将示例配置指向不同的索引/库冒充同一实验。若服务未运行，先在项目根目录只查看现有容器与挂载，勿执行 build、init、数据库初始化或删卷：

```bash
cd /path/to/toutiao
docker ps -a --format 'table {{.Names}}\t{{.Status}}\t{{.Ports}}'
docker inspect toutiao-local-qdrant --format '{{range .Mounts}}{{.Source}} -> {{.Destination}}{{println}}{{end}}'
```

当前 Qdrant 使用 `.runtime/qdrant-s02/storage`，而 `compose.indexing.yaml` 默认指向 `.runtime/qdrant-compose`，故不要盲目执行 Compose up；若容器已存在且停止，核对挂载和业务安排后再分别 `docker start toutiao-local-mysql-1 toutiao-local-redis-1 toutiao-local-qdrant`。如果容器不存在，先确认数据目录和 compose 配置，勿创建空索引覆盖原别名。

## README 与简历候选

README：在 403 篇新闻、7 道已人工核验的小样本上，四种检索策略均将唯一已标注目标排在第 1；每策略 30 次热态测量中，Hybrid P50/P95 为 152/255 ms，Hybrid+Rerank 为 399/487 ms。结果存在样本与标注天花板，不能作为普适准确率。

简历候选：在真实 403 篇新闻索引上建立四策略配对检索基准，记录 Recall@5、MRR@5、NDCG@5 和分阶段延迟；7 题标注样本显示 Hybrid+Rerank 未改善已标注目标的首位命中，配对中位延迟增加 235 ms（样本和标注有限）。

## 未完成

完整 Agent 评估及失败归因、Query Rewrite 和摘要消融、引用正确性与人工忠实度、更大规模索引构建、覆盖率均未完成。应扩充包含多个正负相关结果的人工标注集、复核模型及计价后恢复 Agent 评估；原始全量回答应留在权限受限且忽略 Git 的位置，公开脱敏可核验摘要。
