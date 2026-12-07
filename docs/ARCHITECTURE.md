# 架构与核心设计 · 自来水厂水质规程对话检索与水厂权限失效 (`water_plant_rag`)

- **运行栈**：Python 3.11 标准库（CLI + HTTP JSON API + SQLite WAL）

## 子系统与模块边界

| 子系统 | 核心职责 | 核心源码 | 单元测试 |
| --- | --- | --- | --- |
| `chlorine_turn_tracker` | 化验员余氯/浊度/臭氧-活性炭多轮指代解析与全角/上下标化学式精确字节偏移映射 | `src/water_plant_rag/chlorine_turn_tracker/contracts.py` `src/water_plant_rag/chlorine_turn_tracker/turn_resolver.py` `src/water_plant_rag/chlorine_turn_tracker/service.py` | `tests/test_chlorine_turn_tracker.py` |
| `plant_zone_acl_filter` | 按水厂、净水车间/加药间与岗位密级前置裁剪候选 SOP 并绑定 `config_hash` | `src/water_plant_rag/plant_zone_acl_filter/contracts.py` `src/water_plant_rag/plant_zone_acl_filter/zone_acl_guard.py` `src/water_plant_rag/plant_zone_acl_filter/service.py` | `tests/test_plant_zone_acl_filter.py` |
| `sop_effective_timeline` | 工艺 SOP 半开区间 `[valid_from, valid_to)` 生效过滤、重叠时间窗冲突校验与版本绑定 | `src/water_plant_rag/sop_effective_timeline/contracts.py` `src/water_plant_rag/sop_effective_timeline/timeline_filter.py` `src/water_plant_rag/sop_effective_timeline/service.py` | `tests/test_sop_effective_timeline.py` |
| `turbidity_passage_finder` | BM25+特征哈希向量混合检索、max-shift Softmax、空检索安全返回与自由能 OOD 拒识 | `src/water_plant_rag/turbidity_passage_finder/contracts.py` `src/water_plant_rag/turbidity_passage_finder/passage_retriever.py` `src/water_plant_rag/turbidity_passage_finder/service.py` | `tests/test_turbidity_passage_finder.py` |
| `quote_fidelity_auditor` | 生成处置单逐句引文忠实度与数值对齐核对，阻断作废或跨水厂引文泄露 | `src/water_plant_rag/quote_fidelity_auditor/contracts.py` `src/water_plant_rag/quote_fidelity_auditor/fidelity_verifier.py` `src/water_plant_rag/quote_fidelity_auditor/service.py` | `tests/test_quote_fidelity_auditor.py` |
| `water_sop_registry_db` | SQLite WAL `BEGIN IMMEDIATE` 乐观锁发布/废止/回滚 SOP 并广播 `config_hash` | `src/water_plant_rag/water_sop_registry_db/contracts.py` `src/water_plant_rag/water_sop_registry_db/sop_wal_registry.py` `src/water_plant_rag/water_sop_registry_db/service.py` | `tests/test_water_sop_registry_db.py` |
| `water_rag_evidence` | 处置单溯源台账、权限与废止拦截凭证、版本广播谱系与原子 JSON 导出 | `src/water_plant_rag/water_rag_evidence/contracts.py` `src/water_plant_rag/water_rag_evidence/evidence_journal.py` `src/water_plant_rag/water_rag_evidence/service.py` | `tests/test_water_rag_evidence.py` |

## 关键工程约束与不变量

| 约束编号 | 边界场景与工程实现 | 实现位置 | 回归测试 |
| --- | --- | --- | --- |
| INV-01 | M3：生效时间采用半开区间 `[valid_from, valid_to)`，在 `valid_to` 边界时刻强制判为已届满失效并屏蔽引用 | `src/water_plant_rag/sop_effective_timeline/timeline_filter.py:80` | `tests/test_sop_effective_timeline.py::TestSopEffectiveTimeline::test_half_open_boundary_excludes_valid_to_and_includes_valid_from` |
| INV-02 | M3：同一 `(plant_id, process_code)` 下多条 `ACTIVE` SOP 存在重叠区间时抛 `TimelineOverlapError`，相邻首尾相接区间允许通过 | `src/water_plant_rag/sop_effective_timeline/timeline_filter.py:52` | `tests/test_sop_effective_timeline.py::TestSopEffectiveTimeline::test_overlapping_active_windows_rejected` |
| INV-03 | M6：通过 SQLite `PRAGMA journal_mode=WAL` 与 `BEGIN IMMEDIATE` 检查 `revision`，过期版本号触发 `OptimisticLockError` | `src/water_plant_rag/water_sop_registry_db/sop_wal_registry.py:140` | `tests/test_water_sop_registry_db.py::TestWaterSopRegistryDb::test_optimistic_lock_conflict_on_stale_revision` |
| INV-04 | M4：`stable_softmax` 先减去 `max(logits)` 再计算指数与归一化，避免超大/超小分数引发溢出或 NaN | `src/water_plant_rag/turbidity_passage_finder/passage_retriever.py:75` | `tests/test_turbidity_passage_finder.py::TestTurbidityPassageFinder::test_max_shift_softmax_numerical_stability` |
| INV-05 | M4：权限或时间窗裁剪导致候选规程为空时直接返回 `EMPTY_CANDIDATES`，避免 `max()` 空序列异常或除零 | `src/water_plant_rag/turbidity_passage_finder/service.py:59` | `tests/test_turbidity_passage_finder.py::TestTurbidityPassageFinder::test_empty_candidate_pool_safe_return` |
| INV-06 | M4：计算 max-shift 亥姆霍兹自由能并结合水厂领域锚词判定，拒识机票/股票等非水厂问询 (`OOD_REJECTED`) | `src/water_plant_rag/turbidity_passage_finder/passage_retriever.py:90` | `tests/test_turbidity_passage_finder.py::TestTurbidityPassageFinder::test_ood_non_water_query_rejected_by_free_energy` |
| INV-07 | M1：全角字符与 Unicode 上下标（如 `Ｃｌ₂`、`ＢｒＯ₃⁻`、`０．３６`）归一化时建立逐字符 UTF-8 字节偏移映射表，精确还原原串字节切片 | `src/water_plant_rag/chlorine_turn_tracker/turn_resolver.py:96` | `tests/test_chlorine_turn_tracker.py::TestChlorineTurnTracker::test_fullwidth_and_subscript_byte_offsets` |
| INV-08 | M6/M2/M3/M7：SOP 发布/废止/回滚生成规范 SHA-256 `config_hash` 并同步广播至 M2、M3、M7 清除旧缓存；携带旧哈希调用即被阻断 | `src/water_plant_rag/water_sop_registry_db/service.py:57` | `tests/test_water_sop_registry_db.py::TestWaterSopRegistryDb::test_config_hash_broadcast_across_three_modules` |
