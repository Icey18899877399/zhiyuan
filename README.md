# 智源 — 高校智能信息服务平台

> 中国传媒大学计算机与网络空间安全学院学生作品。把分散在教务处、各学院网站、就业网、学院公众号上的校园通知统一聚合到一个数据库，按学业 / 活动 / 党团 / 就业 / 行政五个话题做检索增强问答。

## 这是个什么

学生原本要在好几个网站之间反复翻找通知，智源做三件事：

1. **聚合**：定时调度的爬虫每 30 分钟自动巡查 3 个数据源，URL + SHA-256 内容哈希双层去重入库
2. **向量化检索**：新通知入库时同步生成 1024 维 embedding 存入 pgvector；问答按 `余弦相似度 × exp(-λ × age_days)` 加权排序，既匹配语义又偏好新内容
3. **可追溯问答**：DeepSeek 生成回答时附带参考来源链接，用户一键跳转学校原文核对

## 技术栈

| 层 | 技术 |
|---|---|
| 后端框架 | FastAPI 0.115+，单端口同时托管 API 与前端静态 |
| 数据库 | PostgreSQL 16 + pgvector 扩展（向量列 + IVFFLAT 余弦索引） |
| ORM / 迁移 | SQLAlchemy 2.x async + asyncpg + Alembic |
| 调度 | APScheduler IntervalTrigger，30 分钟轮询 |
| LLM | DeepSeek API（问答） |
| Embedding | 智谱 BigModel `embedding-3` / OpenAI 兼容 / disabled 三档可切，无 key 自动降级到关键词检索 |
| 爬虫 | requests + BeautifulSoup4 + lxml |
| 前端 | 原生 HTML / JS / CSS，5 个页面（对话 / 知识库 / 身份 / 我的订阅 / 每日数据） |

## 快速启动

### 0. 前置工具

- Python 3.11+
- Docker Desktop（或参考 [Windows 免 Docker 部署](#windows-免-docker-本地部署)）
- Git

### 1. 克隆 + 装依赖

```bash
git clone https://github.com/Icey18899877399/zhiyuan.git
cd zhiyuan
pip install -e .
```

### 2. 配置

```bash
cp .env.example .env
# 用编辑器打开 .env，至少填 DEEPSEEK_API_KEY
# 如果要用向量检索，再填 EMBEDDING_PROVIDER=zhipu + ZHIPU_API_KEY
```

### 3. 起数据库

```bash
docker compose up -d
docker compose ps   # 等到 zhiyuan-postgres 显示 (healthy)
```

### 4. 建表 + 启用 pgvector

```bash
alembic upgrade head
```

预期看到 3 行 `INFO  [alembic.runtime.migration] Running upgrade ...`，最后一条会在 PG 里跑 `CREATE EXTENSION vector`。

### 5. 启服务

```bash
uvicorn app.main:app --reload
```

浏览器打开 http://localhost:8000 进入对话页。

### Windows 免 Docker 本地部署

没有 Docker / 管理员权限的 Windows 机器，可以用「EDB 免安装版 PostgreSQL + MinGW
编译 pgvector」方案，完整步骤与踩坑记录见
`D:\software\zhiyuan-postgresql\BUILD_pgvector.md`（部署机上的存档）：
initdb 建库 → 编译安装 pgvector → `alembic upgrade head`，其余步骤与上方一致。
本地种子数据：`python -m scripts.import_career_knowledge`（就业域 49 条分域知识）。

### 双轨部署（本机现状）

同一台机器上两套部署并存、可同时运行，数据互相独立：

| 轨道 | 数据库 | 数据库端口 | 服务端口 | 启动方式 |
|---|---|---|---|---|
| A 轨（免 Docker） | 本地 PostgreSQL 16.9 + 编译版 pgvector | 5432 | 8000 | `启动智源平台.bat` |
| B 轨（Docker） | `pgvector/pgvector:pg16` 容器 | 5433 | 8001 | `启动智源平台-Docker.bat` |

- B 轨使用 [`docker-compose.track-b.yml`](docker-compose.track-b.yml)（自包含，端口 5433，
  不影响团队原有的 `docker compose up -d` 单轨用法）；
- B 轨首次部署：`docker compose -f docker-compose.track-b.yml up -d` 后
  以 `DATABASE_URL=postgresql+asyncpg://zhiyuan:zhiyuan_dev_pwd@localhost:5433/zhiyuan`
  跑 `alembic upgrade head` 与种子入库脚本；
- Docker Hub 直连不通时，可先走镜像源再打标签：
  `docker pull docker.m.daocloud.io/pgvector/pgvector:pg16`
  `docker tag docker.m.daocloud.io/pgvector/pgvector:pg16 pgvector/pgvector:pg16`

### 6.（可选）灌种子数据

仓库里 `articles.csv` 是几百条真实校园通知，跑这条立刻入库：

```bash
python -m scripts.import_csv --csv articles.csv --limit 100
```

跑过之后还可以补 embedding（需要 EMBEDDING_PROVIDER 已配）：

```bash
python -m scripts.backfill_embeddings --batch 32
```

## 项目结构

```
zhiyuan/
├── app/
│   ├── main.py                # FastAPI 入口 + lifespan 拉起调度器 + 单端口托管前端
│   ├── config.py              # pydantic-settings：env 集中配置
│   ├── database.py            # 异步引擎 + 会话工厂
│   ├── scheduler.py           # APScheduler：30 分钟一次三个 spider
│   ├── models/                # ORM 模型
│   │   ├── article.py         #   含 pgvector embedding 列
│   │   ├── crawl_run.py       #   每次跑批一条流水
│   │   ├── chat_log.py        #   问答日志
│   │   ├── subscription.py    #   订阅配置：话题 + 关键词
│   │   ├── user.py
│   │   └── user_unread.py     #   订阅匹配出的未读（M5）
│   ├── schemas/               # Pydantic 请求/响应模型
│   ├── api/
│   │   ├── articles.py        # GET /api/articles + categories + sources + 详情
│   │   ├── chat.py            # POST /api/chat（中枢路由 + 领域专家 Agent 主入口）
│   │   ├── intents.py         # GET /api/intents/taxonomy · capability + POST /preview（M3）
│   │   ├── stats.py           # GET /api/stats/daily + crawl-runs
│   │   ├── subscriptions.py   # 订阅配置 / 订阅流 / 已读（M5）
│   │   └── users.py           # POST /api/users/ensure 匿名设备建档（M5）
│   ├── services/
│   │   ├── deepseek.py        # DeepSeek 异步客户端
│   │   ├── embedding.py       # 多 provider embedding（智谱 / OpenAI / disabled）
│   │   ├── retrieval.py       # 向量检索 × 时间衰减；关键词 fallback
│   │   ├── subscription.py    # 订阅匹配 + 派发 + 回填（M5）
│   │   ├── taxonomy.py        # M3 意图体系：领域 / 就业子意图 / 交接规则 / 受众
│   │   ├── recognizer.py      # M3 意图识别：LLM 主路径 + 规则兜底，复合意图拆分
│   │   ├── agents.py          # M3 领域专家 prompt 注册表 + 检索策略 + 画像侧重
│   │   ├── router.py          # M3 中枢路由：调度 → 并行作答 → 结果汇聚
│   │   └── employment_data.py # M3 结构化就业数据查询（指标/年份/专业/学历）
│   ├── data/                  # M3 结构化就业数据 + 60 题评测集（JSON）
│   └── crawler/
│       ├── base.py            # BaseSpider：去重 + CrawlRun 流水 + embedding 钩子
│       ├── classifier.py      # 五话题关键词规则
│       ├── parsers/
│       │   └── wechat_html.py
│       └── spiders/
│           ├── cuc_jwc_notice.py    # 教务处通知
│           ├── cuc_cs_notice.py     # 计网学院通知
│           ├── cuc_career.py        # 就业网通知
│           └── wechat_mp.py         # 学院公众号（需要 cookie + token）
├── alembic/                   # 5 个迁移：init schema → crawl_runs → pgvector + embedding → subscriptions → chat_logs 路由明细
├── frontend/                  # 5 个页面 + 共享 styles.css + common.js（深色模式 / 设备身份 / 未读徽标）
├── scripts/
│   ├── run_crawler.py         # 手动触发任一 spider
│   ├── run_api.py             # uvicorn 启动包装
│   ├── backfill_embeddings.py # 对历史数据幂等回填向量
│   ├── import_csv.py          # 从 articles.csv 灌种子数据
│   └── test_db.py             # 数据库连通烟雾测试
├── tests/                     # pytest 46 例（向量打分 / embedding 降级 / 日界 / 订阅匹配）
├── docs/
│   ├── subscription-module.md # 订阅模块说明（匹配规则 / 数据流 / 接口 / 演示步骤 / 已知限制）
│   └── copyright/             # 软著申请材料（业务理解 / 操作手册 / 申请表 / 60 页代码鉴别）
├── articles.csv               # 校园通知种子数据
├── docker-compose.yml         # pgvector/pgvector:pg16
├── pyproject.toml             # 依赖 + ruff + pytest 配置
└── .env.example
```

## 多人协作：数据库同步

每个开发者本地都是各自的 Docker PG 容器，**数据不会自动共享**。需要让所有人看到一致的数据时（演示、对账、测试），用 `scripts/db_sync.py` 走"导出 → 微信发文件 → 导入"流程：

```bash
# 你这边导出（数据多的那台机器）
python -m scripts.db_sync dump
# → 输出 dumps/zhiyuan_20260520_093015.sql，发给同学

# 同学拿到文件后导入（先确保他本地 docker compose up -d 起来了）
python -m scripts.db_sync restore dumps/zhiyuan_20260520_093015.sql
```

`dumps/` 已在 `.gitignore`，SQL 不会被误提交到仓库；体量一般几百 KB 到几 MB，微信群直接发即可。如果未来想 7×24 共享数据，路线是迁到云主机 / 学校实验室服务器跑同一份 Postgres，所有人 `.env` 指向同一个连接串。

## 常用命令

| 操作 | 命令 |
|---|---|
| 启动数据库 | `docker compose up -d` |
| 停止数据库 | `docker compose down` |
| 进 psql | `docker exec -it zhiyuan-postgres psql -U zhiyuan -d zhiyuan` |
| 跑迁移 | `alembic upgrade head` |
| 回滚一步 | `alembic downgrade -1` |
| 启服务 | `uvicorn app.main:app --reload` |
| 手动爬一次 | `python -m scripts.run_crawler cuc_jwc_notice --max 5` |
| 回填 embedding | `python -m scripts.backfill_embeddings --batch 32` |
| 导出数据库 | `python -m scripts.db_sync dump` |
| 导入数据库 | `python -m scripts.db_sync restore dumps/<file>.sql` |
| 跑测试 | `pytest tests/` |
| 静态检查 | `ruff check app scripts tests` |

## 核心 API（浏览器 Try it out 入口：`/docs`）

| 方法 | 路径 | 用途 |
|---|---|---|
| POST | `/api/chat` | 智能问答（M3：中枢路由自动识别意图 → 领域专家 Agent 调度 → 回答 + 路由明细） |
| GET | `/api/intents/taxonomy` | 意图体系总览（领域 / 就业子意图 / 交接规则 / 受众画像） |
| GET | `/api/intents/capability` | 结构化就业数据能力概况 |
| POST | `/api/intents/preview` | 路由预览：只识别与规划调度，不生成回答（路由总览页用） |
| GET | `/api/articles` | 文章列表，支持 `category` / `source` / `keyword` 筛选 |
| GET | `/api/articles/categories` | 分类聚合（前端做筛选 tab） |
| GET | `/api/articles/{id}` | 单篇文章详情 |
| GET | `/api/stats/daily?date=YYYY-MM-DD` | 当日爬虫巡查 + 新增 + 问答统计 |
| GET | `/api/stats/crawl-runs?limit=20` | 最近 N 次跑批流水 |
| POST | `/api/users/ensure` | 按 openid 幂等建用户档（订阅模块的身份入口） |
| GET | `/api/subscriptions/topics` | 可选订阅话题 + 各类通知数 |
| GET | `/api/subscriptions/{uid}` | 读订阅配置与未读总数 |
| PUT | `/api/subscriptions/{uid}` | 保存话题+关键词（+ 可选 `enabled` 暂停/恢复），自动回填历史匹配 |
| GET | `/api/subscriptions/{uid}/feed` | 订阅流，支持 `unread_only` |
| POST | `/api/subscriptions/{uid}/read` | 标记已读（指定文章或全部） |
| GET | `/api/health` | 健康检查 |

## 关键设计点

### 中枢路由：意图识别 + 多智能体协同调度（M3）

```
问题 → 意图识别（LLM 优先 / 规则兜底）
     → 单一领域：领域专家 Agent 检索 + 作答
     → 复合意图：拆分子问题 → 多领域 Agent 并行作答 → 结果汇聚
就业域先查「结构化就业数据表」，统计对照类问题直接查表作答；
结合学院/年级/标签画像对低年级、毕业年级、研究生、升学群体给出不同侧重。
```

- 意图体系、就业域 6 子意图、跨 Agent 交接规则、受众画像全部定义在
  `app/services/taxonomy.py`（单一事实来源，`/api/intents/taxonomy` 直接序列化）
- 识别链路 `ROUTER_MODE=auto`（默认，LLM 失败自动降级规则）/ `llm` / `rule`
- 无 `DEEPSEEK_API_KEY` 时整体降级为检索式回答，链路仍完整可用
- 评测：`python -m scripts.run_eval` 跑 60 题评测集，输出准确率 + 失分清单 +
  修订台账（`evals/report_*.json`），规则基线 60/60 = 100%（通过线 88%）
- 设计文档：[`docs/intent-routing-module.md`](docs/intent-routing-module.md)

### 动态 RAG 检索打分公式

```
score = cosine_similarity(query_emb, article_emb) * exp(-lambda * age_days)
```

- `cosine_similarity`：pgvector 的 `1 - (embedding <=> query)`
- `age_days`：当前时间到 `publish_time`（缺失退回 `crawled_at`）的天数
- `lambda` 默认 0.05，半衰期约 14 天；环境变量 `TIME_DECAY_LAMBDA` 可调

实现见 `app/services/retrieval.py` 的 `_search_by_vector()` 与暴露给测试的 `time_decay_score()`。

### Embedding 不可用时的降级

`app/services/embedding.py` 抽象 `EmbeddingClient`，默认提供智谱 + OpenAI 两个 provider。任何一种情况下都会静默退化到 disabled 状态：
- `EMBEDDING_PROVIDER=disabled`（默认）
- 选了 provider 但对应 API Key 缺失
- 真实调用抛错（网络 / 配额）

降级后 `retrieval.search_articles()` 自动走 `_search_by_keyword()`（中文 bi-gram + ILIKE），对调用方完全透明。

### 动态 RAG 度量与验收

`scripts/evaluate_rag.py` 可基于人工标注的 JSONL 语料报告 Recall@K、Precision@K、MRR、分级 nDCG、无结果误召回、分类越界和检索延迟，并支持阈值门禁。评测数据和运行说明见 `evals/rag/README.md`；评测标签使用文章 `source_url`，不依赖数据库自增 ID。

运行正式检索评测前，可先用 `scripts/audit_rag_dataset.py` 检查黄金集题量、五个领域与代表性题型覆盖、无答案样本及时间敏感问题的等级标注完整性。

关键词模式默认不调用外部服务；`--mode configured` 会使用当前 embedding 配置，可能逐问题调用远端 API。数据库上的真实分数须待 PostgreSQL 可连接且 30–50 条人工核验问题集准备完成后生成。

答案侧另有离线引用映射评测（`scripts/evaluate_rag_answers.py`）、人工 claim 支持度评测（`scripts/evaluate_rag_claims.py`）、双审核员一致性检查（`scripts/compare_rag_reviews.py`）和分歧裁定及最终评分（`scripts/prepare_rag_adjudication.py`、`scripts/evaluate_rag_adjudication.py`），读取保存的回答与逐项审核 JSONL，不调用模型或数据库。检索、引用结构、人工语义支持度和审核可靠性是不同验收维度；黄金集、真实回答样本与人工审核完成前，均不代表线上指标已达标。

所有离线阶段完成后，可用 `scripts/validate_rag_acceptance.py` 校验关键词/向量检索双报告、样本覆盖、门槛配置及输入哈希是否来自同一验收集。该工具输出 `ready` 只表示离线指标包完整且通过配置门禁，不代表 PostgreSQL + 真实大模型端到端验收已完成。

### 增量入库

`app/crawler/base.py` 的 `_save_one()` 用 `articles.source_url`（UNIQUE 约束）+ `articles.content_hash`（SHA-256，UNIQUE 约束）双层去重。同一篇文章被不同 spider 重复抓到也只入库一次。

每次跑批由 `BaseSpider.run()` 开/收一条 `crawl_runs` 流水，前端"每日数据"页直接读这张表。

### 订阅匹配与未读派发

新文章入库后立刻做一次订阅匹配，命中的用户各写一条 `user_unread`。匹配语义、身份方案、已知限制等完整说明见 [`docs/subscription-module.md`](docs/subscription-module.md)，这里只记两个容易踩的点：

- **派发必须用 `begin_nested()`（SAVEPOINT）隔离**。asyncpg 里一条语句失败会把整个事务标记为 aborted，紧接着 `run()` 的 `commit()` 会把刚爬到的文章一起回滚——提醒功能故障反而吃掉核心入库。SAVEPOINT 让派发单独回滚，文章照常提交。
- **未读插入用 `ON CONFLICT DO NOTHING`**。`user_unread` 的 `(user_id, article_id)` 复合主键天然幂等；用 `DO UPDATE` 的话用户每次改订阅，读过的通知会全部"复活"。

入库有两条路径（`BaseSpider._save_one` 和 `scripts/import_csv.py`），两处都挂了派发——`import_csv` 不走 `_save_one`，漏掉它会导致批量灌库不产生任何订阅未读。

## 开发约定

- 分支：`main` 受保护，所有改动走 PR 合入
- Commit 信息中英文都行，但要说"做了什么、为什么"
- 改 ORM 模型必须同步生成 `alembic revision --autogenerate -m "msg"` 并跑通本地迁移
- 提交前跑一遍 `pytest && ruff check`

### M3 Agent MVP 范围与验收状态

当前代码已覆盖以下 Agent MVP 能力，并由离线测试验证：

- 手动 Agent 路由，以及规则优先、低置信度时由大模型兜底的自动路由
- 复合意图按领域分别检索、并行调用专家；单领域检索或专家失败时保留其他领域的有效结果
- 五个领域专家和一个通用专家的独立提示词
- 返回路由来源、置信度、实际回答方式、引用编号和降级提示
- 没有可用检索资料时不调用专家模型；复合问题跳过缺少资料的领域
- 校验回答中的引用编号是否能映射到返回的来源

M3 最终功能验收已完成（2026-10-14）：PostgreSQL + 真实大模型端到端验证覆盖手动学业路由、自动学业/活动复合路由、来源引用对应关系和无检索上下文时不调用专家；数据库或模型不可用时的降级行为由自动化测试覆盖。黄金集评分、真实检索指标和人工 claim 审核属于可选质量度量，不作为当前 M3 完成门槛。

## 路线图

- [x] **M0** 基础架构（FastAPI / pg / 三个爬虫 / 前端 4 页 / DeepSeek 对接）
- [x] **M1** 动态爬取：APScheduler 30 分钟一次 + crawl_runs 流水 + daily 真数据
- [x] **M2** 动态 RAG：pgvector + embedding × 时间衰减 + 降级机制
- [x] **M3** 多智能体路由：LLM 意图识别 + 规则兜底、复合意图拆分并行、6 领域专家 prompt、
      就业域 6 子意图与结构化就业数据问答、受众画像差异化回答、60 题评测集
      （详见 [`docs/intent-routing-module.md`](docs/intent-routing-module.md)）
- [ ] **M4** 微信公众号载体 + 5 秒异步响应架构
- [~] **M5** 用户画像精准检索 + 关键词订阅主动推送
      —— 关键词订阅与更新提醒已完成（话题/关键词订阅、入库实时匹配、历史回填、
      未读状态、跨页未读徽标、「我的订阅」页）；用户画像精准检索部分待做

## 软著申请

`docs/copyright/` 下有完整的 V1.0 软著申报材料草稿：

- `业务理解.md` — 项目业务口径
- `操作手册.md` — 9 章操作手册（含截图占位）
- `代码提取清单.md` — 60 页代码鉴别材料的选材规则
- `申请表信息.md` — 中国版权保护中心线上填报字段表
- `智源-代码-前部.md` / `智源-代码-后部.md` — 实测拼装的 60 页源代码鉴别材料

代码鉴别材料由 `scripts/build_copyright_code_doc.py` 从仓库真实文件读取后拼装，保证审核员可复现。

## 著作权

中国传媒大学。开发者：梁信、刘嘉乐。
