# 查询理解驱动的混合检索 · 工程执行约束文档

> 版本：v1.0（2026-12-14）
> 适用分支：建议新开 `feature/query-understanding-hybrid-retrieval`，基于当前 `feature/m3-intent-routing`
> 性质：本文是**执行约束/合同**。所有开发动作以本文的"必须/禁止/白名单/契约"为准；与本文冲突时，先改本文再改代码。

---

## 0. 术语

| 词 | 含义 |
|---|---|
| 查询理解（QU） | 用小模型/LLM 把用户原话解析成结构化检索计划（意图 + 实体 + 改写查询 + 子问题） |
| QueryPlan | 查询理解的统一输出结构，见 §3.1，是识别层与检索层之间的**唯一契约** |
| 语义向量 | 用 embedding 把文字压成高维坐标，按余弦相似度召回（本项目已实现） |
| 混合检索 | 向量召回 + 关键词召回 + 结构化过滤 + 时间衰减，融合成一个最终分数 |
| 硬过滤 | 对**已存在的数据库列**做 SQL `WHERE`（category / source / publish_time） |
| 软匹配 | 用实体改写查询、补充关键词，交给向量/关键词去"比意思" |

---

## 1. 目标与非目标

### 1.1 目标
- 在**不改动现有 RAG 主链路语义**的前提下，把"用户原话 → 检索"升级为"用户原话 → QueryPlan → 混合检索"。
- 让检索同时具备：意图过滤、结构化硬过滤、实体改写、向量召回、关键词召回、时间衰减。
- 所有升级必须**可评测、可回退、有兜底**。

### 1.2 非目标（本次不做，明确排除）
- 不为文章新增结构化元数据抽取（专业/学院/年份等目前是正文里的自由文本，不是列）。
- 不引入第二个大模型/本地小模型（先复用现有 DeepSeek）。
- 不替换 `pgvector`，不引入 Elasticsearch/向量库迁移。
- 不做多轮指代消解、不做主动澄清（另立任务）。

### 1.3 禁止项（红线）
- **禁止**在盲测集上做任何调参或选型（train-on-test）。
- **禁止**为单个实体/子字段各调一次 LLM；一次问题最多 1 次查询理解调用。
- **禁止**新增白名单之外的自由实体字段（§3.2）。
- **禁止**改变 `search_articles` 的既有返回类型或破坏既有调用方。
- **禁止**去掉时间衰减或去掉"向量→关键词"降级链。
- **禁止**在检索阶段新增网络调用（除既有 embedding 客户端）。

---

## 2. 总体架构与数据流

```
用户原话 question
      │
      ▼
[1] 查询理解 recognize()                    app/services/recognizer.py
       LLM 路径（temperature=0, JSON）→ 失败/无 Key → 规则路径
       输出 QueryPlan（见 §3.1）
      │
      ▼
[2] 调度计划 router 生成 dispatch            app/services/router.py
       按 primary/secondary 决定调哪些领域；compound 拆子问题
      │
      ▼
[3] 混合检索 search_articles()              app/services/retrieval.py
       硬过滤（category/source/time）→ 向量召回 + 关键词召回 → 融合打分
       融合公式 hybrid_score()（见 §3.3，纯函数）
      │
      ▼
[4] 领域专家作答 + 汇聚                      router / agents
      │
      ▼
[5] 落库 routing_meta 记录 QueryPlan 与融合明细（可复盘）
```

约束：**每一层都必须能独立降级**，降级时记录原因（`log.warning` + `routing_meta`），不得把异常抛给最终用户。

---

## 3. 核心契约

### 3.1 QueryPlan（识别层 → 检索层的唯一契约）

在 `IntentResult` 上**扩展**（不新建第二个结构，避免两份真相）：

```python
@dataclass
class IntentResult:
    primary: str                       # 主责领域 key（既有）
    secondary: list[str]               # 复合次要领域（既有）
    compound: bool                     # 既有
    sub_intent: str | None             # 就业子意图（既有）
    sub_queries: list[str]             # 复合子问题（既有）
    confidence: float                  # 既有
    mode: str                          # llm / rule（既有）
    matched_keywords: dict             # 既有
    # —— 本次新增 ——
    rewritten_query: str               # 检索友好改写（失败时=原问题）
    entities: dict                      # 白名单实体，见 §3.2（默认 {}）
    filters: list[FilterClause]         # 硬过滤条件，见 §3.2（默认 []）
```

**LLM 路径要求输出的 JSON 必须包含**（除既有字段外）：

```json
{
  "primary": "career",
  "secondary": [],
  "compound": false,
  "sub_intent": "job",
  "sub_queries": [],
  "confidence": 0.9,
  "rewritten_query": "网络空间安全 本科 招聘 岗位",
  "entities": { "major": "网络空间安全", "degree": "本科" },
  "time_range": { "recent_days": 30 }
}
```

约束：
- `rewritten_query` 必须是**一句可检索的话**：去掉寒暄与疑问语气，补上实体同义词；不得改变原意。
- `entities` / `filters` 取值必须通过 §3.2 白名单校验，非法值一律丢弃（沿用既有 `_valid_key` 思路）。
- LLM 输出缺失新增字段时：`rewritten_query` 回退为原问题，`entities={}`、`filters=[]`，**不因此整体判失败**。

### 3.2 实体与过滤白名单（唯一合法取值）

**实体 `entities`（软匹配用，不直接当 SQL 条件）：**

| 字段 | 类型 | 合法值约束 | 用途 |
|---|---|---|---|
| college | str\|null | 任意学院名，截断 ≤32 字符 | 注入改写/关键词 |
| major | str\|null | 任意专业名，≤32 字符 | 注入改写/关键词 |
| degree | str\|null | 枚举：本科/硕士/博士 | 注入改写/关键词 |
| year | int\|null | 1900–2100 | 注入改写/关键词 |
| audience | str\|null | 枚举：新生/毕业生/低年级/研究生/党员/团员/全体 | 注入改写/关键词 |

**硬过滤 `filters`（只允许命中现有 `articles` 列）：**

| 过滤项 | 对应列 | 合法值 |
|---|---|---|
| category | articles.category | 学业/活动/党团/就业/其他 |
| source | articles.source | 现有 source 值之一，`=` |
| time_range.recent_days | articles.publish_time | int，1–365 |
| time_range.start / end | articles.publish_time | ISO 日期，start ≤ end |

**约束：`filters` 只允许对上述三列做过滤。** 专业/学院/年份/学历一律走 `entities` → 改写/关键词，**不得**因为要过滤而新增列。若未来确有需要，必须另立"文章元数据抽取"任务并走 alembic。

### 3.3 检索融合打分公式（纯函数，必须单测）

```python
def hybrid_score(
    cos_sim: float | None,     # 向量余弦相似度（pgvector，clamp 到 [0,1]）
    kw_score: float,           # 关键词命中分（_search_by_keyword 的 score_expr，归一化到 [0,1]）
    age_days: float,
    *,
    w_v: float = 0.7,
    w_k: float = 0.3,
    lam: float | None = None,
) -> float:
    lam = lam if lam is not None else settings.time_decay_lambda
    components = []
    weights = []
    if cos_sim is not None:
        components.append(max(0.0, min(1.0, cos_sim))); weights.append(w_v)
    if kw_score > 0:
        components.append(min(1.0, kw_score / 3.0));        weights.append(w_k)
    if not components:
        return 0.0
    total = sum(weights)
    base = sum(c * w / total for c, w in zip(components, weights))
    return base * math.exp(-lam * max(0.0, age_days))
```

候选集构造（`search_articles` 内）：
1. 向量召回 `M` 条（若 embedding 可用）＋ 关键词召回 `M` 条，`M = top_k * 2`（默认 10）；
2. 按 `article_id` 并集去重；
3. 对每个候选算 `hybrid_score`；
4. 按分数降序取前 `top_k`。

约束：
- 向量缺失 → 只算关键词分（`w_k` 自动归一化为 1）；关键词缺失 → 只算向量分。
- 两者都缺失 → 按 `publish_time desc` 兜底（保持既有行为）。
- 时间衰减**只乘一次**，且保留默认 `lambda`（14 天半衰期）可配置。

### 3.4 检索函数签名（向后兼容）

```python
async def search_articles(
    db: AsyncSession,
    question: str,
    *,
    category: str | None = None,          # 既有，继续生效
    top_k: int = 5,                        # 既有
    rewritten_query: str | None = None,    # 新增：优先用它做向量/关键词，缺省用 question
    filters: list[FilterClause] | None = None,  # 新增：白名单硬过滤，缺省无
) -> list[RetrievedArticle]:               # 返回类型不变
```

约束：`router.py` 现有调用**不传新参数也能跑**，保证迁移期零破坏。

---

## 4. 硬性约束

### 4.1 LLM 调用约束
- 查询理解复用现有 DeepSeek 客户端；`temperature=0`；JSON 严格解析；超时沿用 `settings.router_llm_timeout`。
- 单次问题最多 **1 次**查询理解 LLM 调用；失败静默走规则路径，**不得**重试多轮导致延迟叠加。
- 本次**不引入**第二个模型/本地小模型。若后续要做，须先在盲测集上给出"成本/延迟/准确率"三张对比表并更新本文。

### 4.2 检索约束
- 检索阶段**只允许**已有的 embedding 网络调用；不得新增 API 依赖。
- 单 `AsyncSession` 内检索必须串行（既有约束，保留）。
- 融合必须走 `hybrid_score` 纯函数；禁止在 SQL 里写不可测试的复杂表达式。

### 4.3 落库与可观测
- `routing_meta`（JSONB）必须记录：`query_plan`（rewritten_query / entities / filters）、融合模式（vector+kw / vector-only / kw-only / recency）、每路命中数、降级原因。
- 每次降级必须 `log.warning` 并携带可定位字段（question 摘要 + 原因）。

### 4.4 性能预算
- 查询理解：单次超时 ≤ 8s（沿用），目标 P95 ≤ 3s。
- 检索：不新增网络往返，目标 P95 ≤ 200ms。
- 全链路：P95 ≤ 8s（沿用现有 LLM 作答超时作为上限）。
- 单次问答 LLM 调用次数上限 = 1（查询理解）＋ 领域专家数（≤ 领域数）＋ 1（复合合并）。**不得**再叠加。

### 4.5 成本预算
- 查询理解复用现有 DeepSeek 一次调用，`max_tokens` 上限 400（结构化输出足够，防止超长）。
- 禁止为每个实体、每个子问题各发起一次理解调用。

---

## 5. 降级链（逐层，必须保留）

按优先级，上一级失败自动落到下一级，且不打断用户：

1. 查询理解：`LLM` → `规则`（规则结果：`rewritten_query=原问题`，`entities={}`，`filters=[]`）。
2. 检索：`向量+关键词融合` → `关键词 only` → `按时间倒序兜底`。
3. 就业数据子意图：`结构化表命中` → 未命中回落 `文本检索`（既有行为）。
4. 作答：`领域专家 LLM` → 失败回落 `检索式回答`（既有行为）。

---

## 6. 文件与模块边界

| 文件 | 动作 | 约束 |
|---|---|---|
| `app/services/recognizer.py` | 扩展 `IntentResult` 与 LLM prompt、规则路径补默认值 | 新增字段必须向后兼容（有默认值） |
| `app/services/taxonomy.py` | 新增实体/过滤白名单常量 | 白名单是**唯一**来源，其他模块不得自造 |
| `app/services/retrieval.py` | 新增 `hybrid_score` 纯函数 + `search_articles` 可选参数 | 返回类型不变 |
| `app/services/router.py` | 检索前传入 `rewritten_query` / `filters` | 不得破坏手动指定领域与画像逻辑 |
| `app/schemas/chat.py` | `routing` 响应字段按需扩展 | 保留旧字段 |
| `app/models/chat_log.py` | 仅扩展 `routing_meta` 内容 | 不新增列（JSONB 已够用） |
| `tests/` | 为 `hybrid_score`、白名单校验、降级链各写单测 | 纯函数优先，连库测试延后 |

**不得改动**（除非本文先变更）：`app/crawler/*`、`alembic` 既有迁移、`frontend` 既有页面行为。

---

## 7. 验收标准与评测约束

### 7.1 先测基线（Gate 0，未过不得动代码）
- 在**盲测集**（≥100 条真实日志标注，与 60 题开发集分离）上测定三项基线：
  - 路由准确率（既有口径）；
  - 检索 `Recall@5`、`MRR@5`；
  - 端到端人工评分（30 题，1–5 分）。

### 7.2 目标指标
- 路由准确率：≥ 88%（保留既有通过线），且**不劣于基线**。
- 检索 `Recall@5`：相对基线**提升 ≥ 5 个百分点**，且 `MRR@5` 不下降。
- 端到端人工分：平均 ≥ 基线，无 1 分（完全跑偏）样本新增。

### 7.3 评测纪律
- 开发集（60 题）可调参；**盲测集全程冻结**，只用于 Gate 0 与最终验收。
- 任何"改关键词/改权重/改 prompt"都必须复测并写入 `evals/` 台账。
- 新增评测用例必须同时补 pytest 参数化断言。

---

## 8. 执行顺序（每步是一个可合入的 PR，带 gate）

| 步骤 | 内容 | 合入门槛 |
|---|---|---|
| Gate 0 | 导出日志建盲测集，测三项基线 | 基线报告入库 |
| PR 1 | 扩展 `IntentResult` + LLM/规则双路径 + 白名单校验 + 单测 | `pytest && ruff` 通过，路由不劣化 |
| PR 2 | `hybrid_score` 纯函数 + `search_articles` 可选参数 + 单测 | 融合公式单测覆盖边界 |
| PR 3 | `router` 接入 `rewritten_query` / `filters` + 落库明细 | 端到端可演示，降级链可验证 |
| PR 4 | 盲测集复测 + 修订 + 报告 | 达成 §7.2 指标 |

每个 PR 的验收以 §7 指标为准，任一指标劣化即回退该 PR 重做。

---

## 9. 工程与协作约束

- 分支：新开 `feature/query-understanding-hybrid-retrieval`；`main` 受保护，一切走 PR。
- 改 ORM/表/索引 → 必须同步 `alembic revision`；本方案原则上不新增列。
- 提交信息：说清"做了什么、为什么"。
- 提交前：`pytest && ruff check` 必须通过。
- 文档：本文变更与代码变更必须同一 PR 提交。

---

## 附：与现有代码的对应关系

| 本文约定 | 现有代码锚点 |
|---|---|
| QueryPlan = 扩展 `IntentResult` | `app/services/recognizer.py` `IntentResult` |
| 向量召回 + 时间衰减 | `app/services/retrieval.py:133` `_search_by_vector` |
| 关键词召回 | `app/services/retrieval.py:157` `_search_by_keyword` |
| 时间衰减公式 | `app/services/retrieval.py:123` `time_decay_score` |
| 白名单校验思路 | `app/services/recognizer.py:275` `_valid_key` |
| 结构化查询范式（可泛化参考） | `app/services/employment_data.py` `query_employment_data` |
| 路由接入点 | `app/services/router.py:106` `_retrieve_for_domain` |
