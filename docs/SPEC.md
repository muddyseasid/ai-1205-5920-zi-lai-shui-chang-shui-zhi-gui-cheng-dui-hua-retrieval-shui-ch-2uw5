# 系统接口与流程规范 (`SPEC.md`)

## 1. 核心业务流

自来水厂化验员发起多轮加氯、浊度或臭氧-活性炭问询时，请求依次经过七个独立子模块处理：

1. **多轮指代解析 (`chlorine_turn_tracker`)**：归一化全角字母/数字与上下标化学式（`Cl₂`、`NaClO`、`NH₂Cl`、`O₃`、`BrO₃⁻`、`ClO₂⁻`），生成精确原始 UTF-8 字节偏移表；结合对话状态补全省略的净水车间与前序指标。
2. **水厂权限前置裁剪 (`plant_zone_acl_filter`)**：核验请求角色所属 `allowed_plants`、`allowed_zones` 与 `clearance` 等级，跨厂或越权车间 SOP 在进入检索前即被剔除并记入拒绝列表；同时校验调用方 `expected_config_hash`。
3. **生效时点与时间窗校验 (`sop_effective_timeline`)**：校验同一 `(plant_id, process_code)` 下的 `ACTIVE` 规程无重叠时间窗，并按半开区间 `[valid_from, valid_to)` 屏蔽已废止或未生效 SOP。
4. **混合检索与 OOD 拒识 (`turbidity_passage_finder`)**：在合法且生效的条款集合内执行 BM25 + 64 维特征哈希余弦相似度混合打分，采用 max-shift Softmax 归一化，并通过校准亥姆霍兹自由能拦截非水厂问询。
5. **实测条件闸门与条款分级 (`condition_guard`)**：将化验员上报的余氯等浓度统一归一化到 mg/L（μg/L、µg/L、ug/L 与全角形式按 1000:1 换算），按条款的组合前置条件严格求值：`<`/`>` 两端为严格边界，`不低于`/`不超过` 为含边界，多条件以“且”逻辑同时成立才触发；不满足组合条件的增投/调节条款一律降级为参考，禁止进入操作处置单。控制目标、限值、校准/监测类条款恒为参考，警戒线“接近”按阈值 90% 带宽判定。
6. **化验室读数台账与更正重算 (`lab_reading_ledger`)**：每个实测读数按 `(session_id, plant_id, metric)` 维护 ACTIVE/SUPERSEDED 生命周期；化验室更正读数时旧读数置 SUPERSEDED、引用该读数的旧处置凭证置 SUPERSEDED，并基于新读数一起重算检索与处置单。
7. **逐句引文忠实度审计 (`quote_fidelity_auditor`)**：生成带 `[sop_id|条款号]` 锚定的处置单，逐句核验引文是否越权、是否引用作废 SOP，以及关键数值（投加量、浊度、余氯限值）是否与原条款完全一致；处置单拆分为可执行 `sentences` 与仅供查阅的 `reference_sentences`。
8. **WAL 乐观锁版本管理 (`water_sop_registry_db`)**：基于 `PRAGMA journal_mode=WAL` 与 `BEGIN IMMEDIATE` 完成 SOP 发布、废止和回滚，更新 `water_config_state` 并发起 `config_hash` 广播。
9. **溯源凭证与原子导出 (`water_rag_evidence`)**：沉淀完整处置台账与拦截证明，支持 `tempfile` + `os.fsync` + `os.replace` 原子 JSON 文件导出。

## 2. HTTP API 契约

| 方法 | 路径 | 请求体 / 参数 | 响应码 | 说明 |
| :--- | :--- | :--- | :--- | :--- |
| `GET` | `/healthz` | 无 | `200` | 返回服务状态、`journal_mode`、`config_hash`、`version_seq` |
| `GET` | `/routes` | 无 | `200` | 返回已注册接口清单 |
| `POST` | `/api/v1/water-rag/ask` | `role_id`, `plant_id`, `query`, `query_ts`, `session_id?`, `expected_config_hash?`, `readings?` | `200`, `400`, `409`, `422` | 执行完整对话检索、条件闸门、审计并返回处置单与拦截凭证；哈希过期返回 `409`；响应含 `measured_readings`、`condition_guard` 与 `disposal_sheet.reference_sentences` |
| `POST` | `/api/v1/water-rag/readings/correct` | `role_id`, `plant_id`, `session_id`, `query_ts`, `readings`, `query?`, `expected_config_hash?` | `200`, `400`, `409`, `422` | 化验室更正读数：旧读数与旧处置凭证置 SUPERSEDED，并基于新读数一起重算检索与处置单 |
| `GET` | `/api/v1/water-rag/readings` | `?session_id=...&plant_id=...` | `200`, `400` | 返回会话当前 ACTIVE 读数与含 SUPERSEDED 的完整读数生命周期 |
| `POST` | `/api/v1/water-rag/sop/publish` | `sop_id`, `expected_revision`, `operator_id`, `change_summary`, `new_passages?`, `new_valid_from?`, `new_valid_to?`, `status?` | `200`, `403`, `404`, `409`, `422` | 乐观锁发布新修订并广播 `config_hash`；版本冲突或时间窗重叠返回 `409` |
| `POST` | `/api/v1/water-rag/sop/rollback` | `sop_id`, `target_revision`, `expected_revision`, `operator_id`, `reason?` | `200`, `403`, `404`, `409` | 回滚到指定历史修订并生成单调递增版本号 |
| `GET` | `/api/v1/water-rag/evidence/recent` | `?limit=20` | `200`, `400` | 查询最新处置凭证与 `config_hash` 广播事件列表 |

## 3. CLI 子命令契约

- `python3 -m water_plant_rag.cli demo`：运行多轮加氯/臭氧对话、SOP 发布广播与原子导出，输出标准 JSON。
- `python3 -m water_plant_rag.cli degraded`：运行 `valid_to` 边界失效、跨厂 ACL 隔离、OOD 拒识、旧 `config_hash` 拦截与乐观锁冲突场景，输出标准 JSON。
- `python3 -m water_plant_rag.cli ask-sop --role ... --plant ... --query ... --at ...`：单轮终端问询。
- `python3 -m water_plant_rag.cli publish-sop --sop-id ... --expected-revision ... --operator ... --summary ...`：终端发布 SOP 修订。
