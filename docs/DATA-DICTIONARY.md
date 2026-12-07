# 数据字典 (`DATA-DICTIONARY.md`)

## 1. SQLite WAL 核心表结构 (`water_wal_db.py`)

### 1.1 `water_sops`（现行水厂工艺 SOP 主表）

| 字段 | 类型 | 约束 | 说明 |
| :--- | :--- | :--- | :--- |
| `sop_id` | `TEXT` | `PRIMARY KEY` | 规程唯一编号，如 `SOP-WP-NORTH-CHL-02` |
| `plant_id` | `TEXT` | `NOT NULL` | 所属水厂代码（`WP-NORTH` / `WP-EAST` / `WP-SOUTH`） |
| `zone_id` | `TEXT` | `NOT NULL` | 所属车间代码（`Z-CHL` / `Z-FLOC` / `Z-O3BAC` / `Z-MEM` / `Z-LAB`） |
| `process_code` | `TEXT` | `NOT NULL` | 工艺工序编码，同厂同工序不允许 `ACTIVE` 时间窗重叠 |
| `title` | `TEXT` | `NOT NULL` | 规程标题 |
| `revision` | `INTEGER` | `NOT NULL` | 乐观锁单调递增版本号 |
| `status` | `TEXT` | `NOT NULL` | 规程状态：`ACTIVE` 或 `DEPRECATED` |
| `valid_from` | `TEXT` | `NOT NULL` | 生效起始 UTC ISO-8601 时间（闭端点） |
| `valid_to` | `TEXT` | `NOT NULL` | 失效截止 UTC ISO-8601 时间（开端点） |
| `required_clearance` | `TEXT` | `NOT NULL` | 最低岗位授权等级 |
| `passages_json` | `TEXT` | `NOT NULL` | 条款段落数组 JSON |
| `updated_at` | `TEXT` | `NOT NULL` | 最近修改 UTC 时间 |
| `updated_by` | `TEXT` | `NOT NULL` | 操作人角色编号 |

### 1.2 `water_sop_revisions`（历史版本快照表）

| 字段 | 类型 | 约束 | 说明 |
| :--- | :--- | :--- | :--- |
| `id` | `INTEGER` | `PRIMARY KEY AUTOINCREMENT` | 流水主键 |
| `sop_id` | `TEXT` | `NOT NULL` | 规程编号 |
| `revision` | `INTEGER` | `NOT NULL` | 修订版本号，`UNIQUE(sop_id, revision)` |
| `status` | `TEXT` | `NOT NULL` | 该版本状态 |
| `valid_from` / `valid_to` | `TEXT` | `NOT NULL` | 该版本生效区间 |
| `passages_json` | `TEXT` | `NOT NULL` | 该版本条款快照 |
| `config_hash` | `TEXT` | `NOT NULL` | 提交后的全库规范 SHA-256 哈希 |
| `change_summary` | `TEXT` | `NOT NULL` | 变更说明 |
| `changed_by` / `changed_at` | `TEXT` | `NOT NULL` | 变更人员与时间 |

### 1.3 `water_config_state`（全局版本哈希状态表）

| 字段 | 类型 | 约束 | 说明 |
| :--- | :--- | :--- | :--- |
| `id` | `INTEGER` | `PRIMARY KEY CHECK (id = 1)` | 单行锁表记录 |
| `config_hash` | `TEXT` | `NOT NULL` | 全量有效/历史 SOP 规范 JSON 的 SHA-256 摘要 |
| `version_seq` | `INTEGER` | `NOT NULL` | 版本广播递增序号 |
| `updated_at` | `TEXT` | `NOT NULL` | 最近广播时间 |

### 1.4 `water_evidence_ledger`（处置溯源凭证表）

| 字段 | 类型 | 约束 | 说明 |
| :--- | :--- | :--- | :--- |
| `receipt_id` | `TEXT` | `PRIMARY KEY` | 凭证编号（`EVD-...`） |
| `session_id` | `TEXT` | `NOT NULL` | 化验员会话编号 |
| `role_id` | `TEXT` | `NOT NULL` | 发起问询的角色编号 |
| `plant_id` | `TEXT` | `NOT NULL` | 目标水厂编号 |
| `query_ts` | `TEXT` | `NOT NULL` | 问询业务时点 |
| `config_hash` | `TEXT` | `NOT NULL` | 本次检索绑定的 SOP 哈希 |
| `status` | `TEXT` | `NOT NULL` | 处置状态（`DISPOSAL_ISSUED` / `OOD_REJECTED` / `EMPTY_CANDIDATES` / `NO_MATCH` / `QUOTE_AUDIT_BLOCKED` / `SUPERSEDED`） |
| `payload_json` | `TEXT` | `NOT NULL` | 完整凭证载荷（含 ACL 拒绝详情、过期拦截列表、引文审计结论、实测读数与参考条款） |
| `created_at` | `TEXT` | `NOT NULL` | 记录生成时间 |

### 1.5 `water_lab_readings`（化验室实测读数台账表）

| 字段 | 类型 | 约束 | 说明 |
| :--- | :--- | :--- | :--- |
| `reading_id` | `TEXT` | `PRIMARY KEY` | 读数编号（`RDG-...`） |
| `session_id` / `plant_id` | `TEXT` | `NOT NULL` | 归属化验会话与水厂，联合定位读数序列 |
| `role_id` | `TEXT` | `NOT NULL` | 上报/更正读数的角色编号 |
| `metric` | `TEXT` | `NOT NULL` | 指标名（`余氯` / `浊度` / `溴酸盐` / `跨膜压差` 等） |
| `canonical_value` | `REAL` | `NOT NULL` | 归一化数值（浓度统一折算为 mg/L，浊度为 NTU） |
| `canonical_unit` | `TEXT` | `NOT NULL` | 归一化单位（`mg/L` / `NTU` / `kPa` / `%`） |
| `raw_value` / `raw_unit` | `REAL` / `TEXT` | `NOT NULL` | 化验员原始报数与原始单位（保留 μg/L 等原值以便溯源） |
| `source` | `TEXT` | `NOT NULL` | 来源（`QUERY` / `CORRECTION`） |
| `status` | `TEXT` | `NOT NULL` | `ACTIVE`（当前生效）或 `SUPERSEDED`（被更正读数取代） |
| `supersedes_reading_id` | `TEXT` | `NOT NULL` | 更正链条上一条读数编号，无则为空串 |
| `query_ts` / `recorded_at` | `TEXT` | `NOT NULL` | 业务时点与落库 UTC 时间 |

## 2. 实体与参数状态枚举

- **化学实体归一化映射**：`Cl₂ -> Cl2`、`NaClO`、`NH₂Cl -> NH2Cl`、`NH₃-N -> NH3-N`、`O₃ -> O3`、`BrO₃⁻ -> BrO3-`、`ClO₂ -> ClO2`、`ClO₂⁻ -> ClO2-`、`PAC`
- **处置单状态**：`DISPOSAL_ISSUED`（通过忠实度核验并签发）、`OOD_REJECTED`（非水厂问询拒识）、`EMPTY_CANDIDATES`（权限/时间窗裁剪后无候选）、`NO_MATCH`（域内无匹配条款）、`QUOTE_AUDIT_BLOCKED`（引文越权或数值偏移被阻断）、`SUPERSEDED`（依据的读数被化验室更正，旧处置建议失效）
- **读数生命周期**：`ACTIVE`（当前生效读数）、`SUPERSEDED`（被同指标更正读数取代的历史值）
- **条件条件判定**：条件状态 `SATISFIED` / `NOT_SATISFIED` / `UNMEASURED`；条款分级 `ACTION`（可执行操作）/ `REFERENCE`（仅参考）；比较算子 `<`、`<=`、`>`、`>=`、`==`、`within`、`approaching`，其中“低于/高于/超过”为严格边界，“不低于/不超过”含边界
- **单位归一化**：浓度类（余氯、氨氮、溴酸盐、亚氯酸盐、臭氧等）统一折算 `μg/L = 0.001 mg/L`；浊度保留 `NTU`，跨膜压差保留 `kPa`
