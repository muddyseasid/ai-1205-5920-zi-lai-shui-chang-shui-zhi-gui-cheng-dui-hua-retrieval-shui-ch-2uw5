# 系统设计文档 · 自来水厂水质规程对话检索与水厂权限失效（`water_plant_rag`）

## 1. 系统定位与架构概览

- **项目代号**：`water_plant_rag`（自来水厂水质规程对话检索与水厂权限失效）
- **领域**：AI/ML - 搜索与推荐
- **运行约束**：Python 3.11 纯标准库（无第三方依赖）
- **业务对象与输出**：对象：自来水厂化验员多轮加氯浊度问询与工艺 SOP 链及厂区 ACL；结果：按生效时点屏蔽作废工艺并绑定水厂权限的处置单
- **运行与存储基线**：零第三方运行时依赖；持久化采用本地 SQLite WAL 事务与原子 JSON 快照写入，支持只读目录挂载下自动回退临时运行目录。

## 2. 子系统职责与模块边界

各功能子系统采用物理子包隔离，仅通过公开契约（`contracts.py` / `service.py` / `__init__.py`）交互，模块依赖保持严格有向无环图（DAG）。

| 子系统 | 核心职责 | 调用入口 | 关键源码 | 对应测试 |
| --- | --- | --- | --- | --- |
| `chlorine_turn_tracker` | 化验员余氯/浊度/臭氧-活性炭多轮指代解析与全角/上下标化学式精确字节偏移映射 | 模块门面 `service.py` | `src/water_plant_rag/chlorine_turn_tracker/contracts.py` `src/water_plant_rag/chlorine_turn_tracker/turn_resolver.py` `src/water_plant_rag/chlorine_turn_tracker/service.py` | `tests/test_chlorine_turn_tracker.py` |
| `plant_zone_acl_filter` | 按水厂、净水车间/加药间与岗位密级前置裁剪候选 SOP 并绑定 `config_hash` | 模块门面 `service.py` | `src/water_plant_rag/plant_zone_acl_filter/contracts.py` `src/water_plant_rag/plant_zone_acl_filter/zone_acl_guard.py` `src/water_plant_rag/plant_zone_acl_filter/service.py` | `tests/test_plant_zone_acl_filter.py` |
| `sop_effective_timeline` | 工艺 SOP 半开区间 `[valid_from, valid_to)` 生效过滤、重叠时间窗冲突校验与版本绑定 | 模块门面 `service.py` | `src/water_plant_rag/sop_effective_timeline/contracts.py` `src/water_plant_rag/sop_effective_timeline/timeline_filter.py` `src/water_plant_rag/sop_effective_timeline/service.py` | `tests/test_sop_effective_timeline.py` |
| `turbidity_passage_finder` | BM25+特征哈希向量混合检索、max-shift Softmax、空检索安全返回与自由能 OOD 拒识 | 模块门面 `service.py` | `src/water_plant_rag/turbidity_passage_finder/contracts.py` `src/water_plant_rag/turbidity_passage_finder/passage_retriever.py` `src/water_plant_rag/turbidity_passage_finder/service.py` | `tests/test_turbidity_passage_finder.py` |
| `condition_guard` | 实测读数 μg/L↔mg/L 单位归一化、组合前置条件严格边界求值、可执行/参考条款分离 | 模块门面 `service.py` | `src/water_plant_rag/condition_guard/contracts.py` `src/water_plant_rag/condition_guard/reading_normalizer.py` `src/water_plant_rag/condition_guard/clause_parser.py` `src/water_plant_rag/condition_guard/condition_evaluator.py` `src/water_plant_rag/condition_guard/service.py` | `tests/test_condition_guard.py` |
| `lab_reading_ledger` | 化验室读数 ACTIVE/SUPERSEDED 台账、更正驱动旧凭证失效与重算 | 模块门面 `service.py` | `src/water_plant_rag/lab_reading_ledger/contracts.py` `src/water_plant_rag/lab_reading_ledger/reading_store.py` `src/water_plant_rag/lab_reading_ledger/service.py` | `tests/test_lab_reading_ledger.py` |
| `quote_fidelity_auditor` | 生成处置单逐句引文忠实度与数值对齐核对，阻断作废或跨水厂引文泄露 | 模块门面 `service.py` | `src/water_plant_rag/quote_fidelity_auditor/contracts.py` `src/water_plant_rag/quote_fidelity_auditor/fidelity_verifier.py` `src/water_plant_rag/quote_fidelity_auditor/service.py` | `tests/test_quote_fidelity_auditor.py` |
| `water_sop_registry_db` | SQLite WAL `BEGIN IMMEDIATE` 乐观锁发布/废止/回滚 SOP 并广播 `config_hash` | 模块门面 `service.py` | `src/water_plant_rag/water_sop_registry_db/contracts.py` `src/water_plant_rag/water_sop_registry_db/sop_wal_registry.py` `src/water_plant_rag/water_sop_registry_db/service.py` | `tests/test_water_sop_registry_db.py` |
| `water_rag_evidence` | 处置单溯源台账、权限与废止拦截凭证、版本广播谱系与原子 JSON 导出 | 模块门面 `service.py` | `src/water_plant_rag/water_rag_evidence/contracts.py` `src/water_plant_rag/water_rag_evidence/evidence_journal.py` `src/water_plant_rag/water_rag_evidence/service.py` | `tests/test_water_rag_evidence.py` |

### 模块调用关系


```text
M1 (chlorine_turn_tracker) M2 (plant_zone_acl_filter) M3 (sop_effective_timeline)
^ ^ ^
| | |
M4 (turbidity_passage_finder) | |
^ | |
+--------------+---------------+----------------------------+
|
M5 (quote_fidelity_auditor)
^
|
M7 (water_rag_evidence) <--- M6 (water_sop_registry_db)
|---> M2, M3 (广播 config_hash)
```

所有跨模块访问均通过 `__init__.py`、`contracts.py` 或 `service.py` 公开接口完成，不跨越任何子包的私有算法实现文件。


## 3. 边界条件与可靠性设计

下表汇总系统在数值计算、时间窗口、并发版本、数据隔离及状态同步等关键边界上的工程保护策略：

| 边界场景 | 异常风险与背景 | 工程实现方案 | 代码位置 | 验证测试 |
| --- | --- | --- | --- | --- |
| 半开时间与数值区间边界 | M3 | 生效时间采用半开区间 `[valid_from, valid_to)`，在 `valid_to` 边界时刻强制判为已届满失效并屏蔽引用 | `src/water_plant_rag/sop_effective_timeline/timeline_filter.py:80` | `tests/test_sop_effective_timeline.py::TestSopEffectiveTimeline::test_half_open_boundary_excludes_valid_to_and_includes_valid_from` |
| 版本生效时间窗重叠控制 | M3 | 同一 `(plant_id, process_code)` 下多条 `ACTIVE` SOP 存在重叠区间时抛 `TimelineOverlapError`，相邻首尾相接区间允许通过 | `src/water_plant_rag/sop_effective_timeline/timeline_filter.py:52` | `tests/test_sop_effective_timeline.py::TestSopEffectiveTimeline::test_overlapping_active_windows_rejected` |
| 并发更新乐观锁冲突拦截 | M6 | 通过 SQLite `PRAGMA journal_mode=WAL` 与 `BEGIN IMMEDIATE` 检查 `revision`，过期版本号触发 `OptimisticLockError` | `src/water_plant_rag/water_sop_registry_db/sop_wal_registry.py:140` | `tests/test_water_sop_registry_db.py::TestWaterSopRegistryDb::test_optimistic_lock_conflict_on_stale_revision` |
| 极端得分数值溢出稳定性 | M4 | `stable_softmax` 先减去 `max(logits)` 再计算指数与归一化，避免超大/超小分数引发溢出或 NaN | `src/water_plant_rag/turbidity_passage_finder/passage_retriever.py:75` | `tests/test_turbidity_passage_finder.py::TestTurbidityPassageFinder::test_max_shift_softmax_numerical_stability` |
| 空集与零正样本安全评测 | M4 | 权限或时间窗裁剪导致候选规程为空时直接返回 `EMPTY_CANDIDATES`，避免 `max()` 空序列异常或除零 | `src/water_plant_rag/turbidity_passage_finder/service.py:59` | `tests/test_turbidity_passage_finder.py::TestTurbidityPassageFinder::test_empty_candidate_pool_safe_return` |
| 置信度校准与分布外拒识 | M4 | 计算 max-shift 亥姆霍兹自由能并结合水厂领域锚词判定，拒识机票/股票等非水厂问询 (`OOD_REJECTED`) | `src/water_plant_rag/turbidity_passage_finder/passage_retriever.py:90` | `tests/test_turbidity_passage_finder.py::TestTurbidityPassageFinder::test_ood_non_water_query_rejected_by_free_energy` |
| 浓度单位等价归一化 | M8 | 余氯等浓度无论按 μg/L 还是 mg/L 报数，统一折算为 mg/L 后再检索与求值，等价数值命中相同条款与结论 | `src/water_plant_rag/condition_guard/reading_normalizer.py` | `tests/test_condition_guard.py::TestReadingNormalization::test_microgram_to_milligram_equivalence` |
| 组合条件两端严格边界 | M8 | “低于/高于/超过”按严格 `<`/`>` 求值，阈值相等不触发；“不低于/不超过”按含边界 `<=`/`>=`；多条件“且”全部满足才允许增投，否则降级参考 | `src/water_plant_rag/condition_guard/condition_evaluator.py` | `tests/test_condition_guard.py::TestConditionGuard::test_strict_lower_bound_equality_blocks_dosing` |
| 操作/参考条款隔离 | M8 | 控制目标、限值、校准监测及条件未满足的条款仅入 `reference_sentences`，值班员可查阅但不会被当成操作指令 | `src/water_plant_rag/quote_fidelity_auditor/fidelity_verifier.py` | `tests/test_condition_guard.py::TestConditionGuard::test_target_range_and_calibration_clauses_are_reference_only` |
| 读数更正失效与重算 | M9 | 化验室更正读数后旧读数置 SUPERSEDED、引用旧读数的处置凭证置 SUPERSEDED，并基于新读数一起重算检索与处置单 | `src/water_plant_rag/lab_reading_ledger/service.py` | `tests/test_lab_reading_ledger.py::TestCorrectionRecomputePipeline::test_correction_invalidates_receipt_and_recomputes_sheet` |
| 多字节混排与偏移映射保真 | M1 | 全角字符与 Unicode 上下标（如 `Ｃｌ₂`、`ＢｒＯ₃⁻`、`０．３６`）归一化时建立逐字符 UTF-8 字节偏移映射表，精确还原原串字节切片 | `src/water_plant_rag/chlorine_turn_tracker/turn_resolver.py:96` | `tests/test_chlorine_turn_tracker.py::TestChlorineTurnTracker::test_fullwidth_and_subscript_byte_offsets` |
| 版本与参数变更缓存自动失效 | M6/M2/M3/M7 | SOP 发布/废止/回滚生成规范 SHA-256 `config_hash` 并同步广播至 M2、M3、M7 清除旧缓存；携带旧哈希调用即被阻断 | `src/water_plant_rag/water_sop_registry_db/service.py:57` | `tests/test_water_sop_registry_db.py::TestWaterSopRegistryDb::test_config_hash_broadcast_across_three_modules` |

## 4. 核心不变式与一致性约束

- **版本与缓存一致性**：每次策略、词典、特征契约或权限配置发生发布或回滚，均生成确定性配置指纹并同步失效关联子系统缓存。
- **并发写原子性**：所有状态切换均在 SQLite WAL 事务内执行版本校验与原子落盘，过期提交直接拒绝并保留错误码。
- **数值与边界稳定性**：概率归一化、方差归约与空集指标计算均经过极端值保护，确保无 `NaN` / `Inf` 或除零异常。

## 5. 运行边界与非目标范围

- 本系统定位为单机离线自足的检索/推荐核心引擎（CLI + 标准库 HTTP 服务），不依赖外部消息队列、分布式向量库或第三方 Python 运行时包。
- 持久化状态默认写入本地 SQLite WAL 数据库与原子 JSON 快照文件；容器部署支持纯标准库跨架构（`arm64` / `amd64`）无网运行。
