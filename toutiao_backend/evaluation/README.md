# S05 离线评估准备

本工具仅验证 JSONL 数据及重算已有预测，不运行模型、不采集新闻、不调用 RAGAS，也不构成正式评估。正式评估前必须完成 C65、逐题人工核验并冻结数据，再取得单次费用授权。

数据每行一个对象：id、question、category、event_group、dataset_version、split（development/test）、answerable、reference_answer、time_condition、evidence（news_id、evidence_id、start、end、grade 0–3）、review_status、reviewer。review_status 默认为 candidate；人工核验时对照来源修订、位置、事实、时间和可回答性，记录真实审核人后方可设置 verified。同一事件组不得跨 split，不得把候选题称作人工核验完成；此校验不能检测跨事件的近重复，也不能证明审核人实际完成核验。多轮及完整版本冻结功能尚未实现。

预测 JSONL 每行包含 id、status（ok/error/timeout），ok 还包含按排名排列的 news_ids（整数）及 evidence_ids（字符串）。调用 `python -m evaluation.runner --cases cases.jsonl --predictions predictions.jsonl --output results.jsonl`，输出文件必须不存在。缺失和失败保留状态。指标在去重后按 K 截断，precision 采用固定 K 分母，未标注默认为零并单独统计；recall 是已标注相关项召回而非全语料召回；无正例的指标为 null，不替代拒答评估。新闻级相关度取同一新闻证据的最高等级，NDCG 使用 2^grade−1。没有语义判分或聚合报告。

`evaluation.estimate.estimate_cost` 仅按调用者提供的次数、每次输入/输出 token 和每百万 token 的双方价格计算 Decimal；缺价格返回 None，货币、重试次数及真实 token 用量须另行注明，不能以估算代替供应商报价。

多轮候选可以附加 turns 列表（每轮 question、answerable、reference_answer），当前证据仍以题目级标注，尚不支持逐轮引用和多轮检索度量；不可将该字段视作多轮评估已完成。`estimate_batch` 逐次计算输入输出 token 的费用并汇总，可将追问、改写及评审分别列入；未知价格保持未知。

`ragas_adapter.evaluate_with_ragas` 是注入式接口，不安装、初始化或调用真实 RAGAS，亦不选择供应商；原注入式付费执行入口当前 fail closed，测试仅验证其拒绝调用。该布尔参数不是 C65、人工核验或费用许可的证明；正式执行必须由操作流程另行核实。尚未验证实际 RAGAS 版本兼容性、评分字段和真实成本。

候选清单使用 `CandidateCase`，可保留可回答性、事件组、划分和等级未知，并保存源修订、物理索引版本和清洗位置对应的原文位置映射。`reviewed_case(candidate, review)` 需要单独提供 `HumanReview`：审核人、类别、事件组、数据版本、划分、可回答性、等级与答案，以及已检查来源和分组的明确声明；它只校验输入契约，不证明任何人真的核验过。正式 `validate_dataset(..., require_verified=True)` 拒绝缺失修订、索引版本或位置映射的证据。索引点 ID 只在对应物理版本内有意义，候选及真实原文不得提交 Git。

`executor.execute` 是注入式异步执行框架，运行前要求显式传入 C65、人工核验、费用授权三个确认布尔值和冻结 JSONL 的 SHA-256；这些值仅是操作员声明，程序不能证明实际授权或核验发生。每条调用前后重新校验摘要，结果以独占新建 JSONL 持久化，保留失败、超时和摘要变化；摘要检查不能排除两次检查间的短暂篡改，正式冻结仍须文件权限和操作流程保障。`SearchAdapter` 复用 S03 SearchCoordinator，核对结果索引版本并最多返回 5；因此重算时 @20/@30 明确标记 unsupported_retrieval_depth，不能宣称已完成该指标。`AnswerAdapter` 通过 ChatExecution 和一个共享 MeteredManager 调用 S04，回答引用不作为检索排名。此接入仅经模拟测试及待独立复审。两者仅以 mock 测试，没有发起正式请求或验证真实成本。

执行器仅允许固定策略、受限 ID 与结果字段，输出独占创建并设为 0600；拒绝未知字段及不符合 ID 格式的内容。离线预测缺少检索深度时所有 K 标记 unknown_retrieval_depth，不计算得分。

执行器从整个冻结题集的证据中确定唯一索引版本，所有成功检索结果（包括无证据题）必须携带且匹配该版本。整个题集都没有证据时必须显式指定 `expected_index_version`，缺失或格式错误时 fail closed；显式版本和题集版本冲突同样拒绝。搜索结果无法提供实际版本时按错误记录，不能视为正常无结果。

`ragas_dependency_status()` 只检查模块是否存在，返回 `not_installed` 或 `available_unverified`，不导入包、不证明兼容。`prepare_ragas_samples(rows)` 是离线转换：每条需唯一 `id` 和状态，成功且可回答的题目需非空 `question`、`response`、`reference_answer`、`retrieved_contexts`，映射为 `user_input`、`response`、`reference`、`retrieved_contexts`；失败、超时、缺失、不可回答保留 ID 和跳过原因，不计作已评分。可注入纯测试 `dataset_factory` 验证数据形状；默认不创建数据集或调用评审。调用方必须保证注入工厂本身无外部副作用。现有预测仅有 ID，不能直接进行语义评估；此映射不检查标注真实性、数据冻结、C65 或费用授权。真实 RAGAS 依赖、具体版本、度量与嵌入适配和实际计费仍未验证；可回答性拒答、多轮逐轮、引用支持/覆盖及人工抽检仍需另行完成。

计次预留仅为单进程估算，journal 使用 0600 和 fsync；供应商价格未知、usage 未知或写入失败停止后续调用，无法保证供应商账单硬上限。进程重启或另建 journal 的跨进程预算控制尚未完成；Judge 尚未接入同一限额，因此不能执行真实 Judge 或正式收费评估。

检索方案必须与适配器及结果策略一致；标注含 time_condition 时因尚无已验证的条件映射，拒绝执行并记录 time_constraint_unverified。`MeteredJudge` 复用 MeteredManager 的共享预算并检查三项操作员声明，只支持证据支持的结构化判定；尚未接入评估执行器、答案快照或真实 RAGAS 语义指标，不能视为正式 Judge 验收通过。

CallBudget 必须显式绑定一个已定价 model_id；同一个共享预算内只允许该模型。消息、结构化 schema 及封装在调用前用 UTF-8 保守估算，不是 Agnes 精确 Tokenizer；估算仍可能与账单不同。当前不支持 Flash 生成与 Pro 评审共用双价目总预算，跨模型 Judge 会在上游请求前拒绝，不能当作双模型评估已完成。

可选 `AnswerAdapter(judge_enabled=True)` 在回答成功持久化后，按用户、会话、回答版本查询受保护历史引用快照并以共享 MeteredManager 调用结构化支持性 Judge；仅执行器门禁上下文内允许 Judge，结果记录版本 ID、状态和布尔判定，不写私有原文或评语。Judge 超时/失败保留已提交答案版本。该逻辑目前仅经 mock 测试，历史快照不是事实核验，尚未完成真实数据库联调和独立复审；不是 RAGAS 全量语义指标，也不应在缺少费用授权时运行。

安全复审后，AnswerAdapter 只有执行器授权上下文内可运行，并在生成前后检查冻结版本与活动 alias；仅前后检查不能证明期间未发生切换后恢复。Judge 由于回答返回时 Redis 准入已释放，当前无论开关均 fail closed 为 blocked_admission，不读取快照、不发出 Judge 请求；此前关于 Judge 可调用的描述已被此状态取代。

可选独立 Judge 子预算现可绑定不同的已定价模型，生成和 Judge 分别保存估算和调用数，`max_total_calls` 为两者上限之和；同一个子预算只允许其绑定模型，未知价格拒绝。两份预算币种需人工确认，当前不自动相加费用；跨进程/重启仍无全局硬上限，真实小批评估前仍须完成复审与费用授权。本能力目前仅经过模拟测试。
