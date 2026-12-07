> 本地环境准备见 [RUNNING.md](RUNNING.md)。当前执行环境不提供 Docker，不要先尝试 `docker compose`。

# 自来水厂水质规程对话检索与水厂权限失效 (`water_plant_rag`)

面向自来水厂化验员与工艺运行人员的纯 Python 3.11 标准库水质规程对话检索系统。系统围绕化验员多轮加氯/浊度/臭氧-活性炭问询、水厂及车间权限裁剪、SOP 生效时间半开区间过滤、混合检索与自由能 OOD 拒识、逐句引文忠实度核验、SQLite WAL 乐观锁版本广播与处置单溯源导出构建，不依赖任何第三方 Python 包。

## 目录结构

- `src/water_plant_rag/core/water_wal_db.py`：SQLite WAL (`PRAGMA journal_mode=WAL`, `BEGIN IMMEDIATE`) 连接与乐观锁底层封装
- `src/water_plant_rag/chlorine_turn_tracker/`：多轮余氯/浊度/臭氧-活性炭指代消解与全角/上下标化学式精确字节偏移映射
- `src/water_plant_rag/plant_zone_acl_filter/`：水厂与净水车间/加药间权限前置裁剪与工艺库 `config_hash` 校验
- `src/water_plant_rag/sop_effective_timeline/`：半开生效区间 `[valid_from, valid_to)` 过滤、重叠时间窗冲突校验与版本绑定
- `src/water_plant_rag/turbidity_passage_finder/`：BM25 + 字符/词向量混合检索、max-shift Softmax、空检索安全返回与自由能 OOD 拒识
- `src/water_plant_rag/condition_guard/`：实测读数单位归一化（μg/L↔mg/L）、组合条件严格边界求值与可执行/参考条款分离
- `src/water_plant_rag/lab_reading_ledger/`：化验室读数台账、读数更动作废旧值与处置凭证失效重算
- `src/water_plant_rag/quote_fidelity_auditor/`：处置单逐句引文忠实度核对与作废/跨厂引文阻断
- `src/water_plant_rag/water_sop_registry_db/`：SOP 版本发布、废止、回滚与 `config_hash` 多模块广播
- `src/water_plant_rag/water_rag_evidence/`：处置单溯源台账、拦截凭证与原子 JSON 导出
- `configs/`：`water_plant_defaults.json`、`water_plant_policies.json` 与 `water_plant_clause_rules.json`（条款条件闸门规则）
- `sample_data/`：水厂规程库、化验员多轮对话样本与异常降级测试样例

## 快速运行

### 1. 运行全量单元测试

```bash
PYTHONPATH=src python3 -m unittest discover -s tests -p "test_*.py" -v
```

### 2. CLI 子命令

```bash
PYTHONPATH=src python3 -m water_plant_rag.cli demo
PYTHONPATH=src python3 -m water_plant_rag.cli degraded
PYTHONPATH=src python3 -m water_plant_rag.cli ask-sop --role CHEMIST_NORTH_CHL --plant WP-NORTH --query "滤后水 Cl₂ 降到 0.32 mg/L 怎么调 NaClO" --at "2026-07-15T08:30:00Z"
PYTHONPATH=src python3 -m water_plant_rag.cli publish-sop --sop-id SOP-WP-NORTH-CHL-02 --expected-revision 1 --operator CHIEF_AUDITOR --summary "上调夏季余氯下限至 0.50 mg/L"
```

### 3. 启动 HTTP API 服务

```bash
PYTHONPATH=src WATER_RAG_DB_PATH=/tmp/water_plant_rag.db python3 -m water_plant_rag.server --host 127.0.0.1 --port 18720
```

核心接口：
- `GET /healthz`
- `GET /routes`
- `POST /api/v1/water-rag/ask`（可选 `readings` 显式读数，余氯支持 μg/L 或 mg/L 报数）
- `POST /api/v1/water-rag/readings/correct`（化验室更正读数，作废旧建议并一起重算检索与处置单）
- `GET /api/v1/water-rag/readings?session_id=...&plant_id=...`（读数 ACTIVE/SUPERSEDED 生命周期）
- `POST /api/v1/water-rag/sop/publish`
- `POST /api/v1/water-rag/sop/rollback`
- `GET /api/v1/water-rag/evidence/recent`

### 4. 容器编排

```bash
docker compose up --build
```
