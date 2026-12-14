"""M3 意图体系定义（中枢路由的"地图"）

本模块是整个意图识别 / 多智能体路由板块的单一事实来源（single source of truth）：
- DOMAINS：平台顶层领域专家 Agent（与 README 路线图 M3 的"6 个领域 prompt"一一对应）
- CAREER_SUB_INTENTS：就业域六个子意图（个人工作规划表第 8 周任务定稿口径）
- HANDOFF_RULES：跨智能体职责边界与交接规则（被中枢路由调度与联调的依据）
- 领域 / 子意图两级关键词表：规则路由的识别依据，也是 LLM 识别失败时的降级路径

设计取舍：
- 纯数据 + dataclass，不引入任何 IO，方便单测与前端 /api/intents/taxonomy 直接序列化；
- 关键词表按"先专后宽"排序，命中即计分，分数相同取表中更靠前者（更专指的词）。
"""
from __future__ import annotations

from dataclasses import dataclass

# ───────────────────────── 顶层领域专家 Agent ─────────────────────────


@dataclass(frozen=True)
class Domain:
    key: str          # 路由内部标识（英文）
    name: str         # 展示名
    emoji: str
    # 对应 articles.category 检索过滤；None = 不限分类（通用问答）
    category: str | None
    intro: str        # 一句话职责，用于 LLM 意图分类提示词与前端展示


DOMAINS: dict[str, Domain] = {
    "study": Domain(
        "study", "学业", "📖", "学业",
        "课程安排、选课、考试与成绩、学分与培养方案、学籍与毕业要求等学业事务",
    ),
    "activity": Domain(
        "activity", "活动", "🪁", "活动",
        "讲座论坛、比赛赛事、文娱展览、社团招新等校园活动资讯",
    ),
    "party": Domain(
        "party", "党团", "🀄", "党团",
        "党员发展、党支部团支组织生活、团课党课、主题教育与评优等党团事务",
    ),
    "career": Domain(
        "career", "就业", "🎓", "就业",
        "岗位机会、升学深造、求职技能、就业手续、学院就业数据、就业活动六大方向的升学与就业服务",
    ),
    "admin": Domain(
        "admin", "行政", "💼", "其他",
        "证明开具、办事流程、校规校纪、后勤与行政事务",
    ),
    "general": Domain(
        "general", "通用", "💬", None,
        "寒暄闲聊、平台使用帮助，以及无法明确归入其他领域的通用问答",
    ),
}

# 前端历史版本传来的 agent 名 → 领域 key（兼容旧接口）
LEGACY_AGENT_MAP: dict[str, str] = {
    "学业": "study", "活动": "activity", "党团": "party",
    "就业": "career", "其他": "admin", "行政": "admin",
}

# ───────────────────────── 就业域子意图体系 ─────────────────────────


@dataclass(frozen=True)
class SubIntent:
    key: str
    name: str
    intro: str
    keywords: tuple[str, ...]


CAREER_SUB_INTENTS: dict[str, SubIntent] = {
    "job": SubIntent(
        "job", "岗位机会",
        "招聘公告、实习岗位、校招社招信息，回答“我能投什么”",
        ("招聘", "校招", "实习", "岗位", "职位", "offer", "社招", "内推", "招录", "用人单位", "投递"),
    ),
    "further_edu": SubIntent(
        "further_edu", "升学深造",
        "保研推免、考研备考、留学申请等继续深造路径，回答“要不要读研、怎么读研”",
        ("保研", "推免", "考研", "夏令营", "预推免", "留学", "雅思", "托福", "读研", "升学", "导师", "复试", "初试"),
    ),
    "skill": SubIntent(
        "skill", "求职技能",
        "简历打磨、面试技巧、笔试准备等求职能力建设",
        ("简历", "面试", "笔试", "求职技巧", "自我介绍", "群面", "实习经验", "项目经验", "作品集"),
    ),
    "procedure": SubIntent(
        "procedure", "就业手续",
        "三方协议、档案户口、报到证、违约改派等毕业与就业办理事项",
        ("三方协议", "报到证", "就业协议", "离校手续", "毕业生手续", "改派", "派遣", "违约", "三方", "档案", "户口", "组织关系转递"),
    ),
    "data": SubIntent(
        "data", "学院就业数据",
        "分专业分学历毕业去向落实率、升学率、灵活就业率、重点群体落实率、主要去向行业与单位等结构化统计",
        ("就业率", "落实率", "升学率", "灵活就业", "就业数据", "就业质量报告", "就业台账", "去向", "就业情况统计", "重点群体", "去了什么行业", "去了哪些单位", "就业情况怎么样"),
    ),
    "event": SubIntent(
        "event", "就业活动",
        "宣讲会、双选会、招聘会、简历门诊等就业相关活动安排",
        ("宣讲会", "双选会", "招聘会", "简历门诊", "简历诊断", "就业指导", "职业规划讲座", "企业参观"),
    ),
}

# ───────────────────────── 领域关键词（规则路由） ─────────────────────────
# 先专后宽：越靠前越专指，同分时先命中者赢

DOMAIN_KEYWORDS: dict[str, tuple[str, ...]] = {
    "career": (
        # 子意图关键词是就业域最强的信号
        *CAREER_SUB_INTENTS["job"].keywords,
        *CAREER_SUB_INTENTS["further_edu"].keywords,
        *CAREER_SUB_INTENTS["skill"].keywords,
        *CAREER_SUB_INTENTS["procedure"].keywords,
        *CAREER_SUB_INTENTS["data"].keywords,
        *CAREER_SUB_INTENTS["event"].keywords,
        "就业", "求职", "找工作", "秋招", "春招", "职业", "职场", "薪资", "待遇",
        "加班", "裁员", "跳槽", "甲方", "乙方", "国企", "央企", "外企", "大厂",
        "考公", "公务员", "事业编", "选调", "三支一扶", "西部计划", "入伍",
    ),
    "study": (
        "选课", "退课", "课表", "学分", "绩点", "成绩", "考试安排", "期末", "补考",
        "重修", "缓考", "培养方案", "教学计划", "教务", "学籍", "毕业设计", "毕设",
        "开题", "中期检查", "答辩", "学位", "四六级", "英语考试", "转专业", "辅修",
        "双学位", "奖学金评定", "学业预警",
    ),
    "party": (
        "党支部", "团支部", "党员", "入党", "党课", "团课", "组织关系转接", "组织生活",
        "团员", "发展对象", "积极分子", "主题党日", "主题团日", "党建", "团委", "团组织",
        "推优", "评优", "评优评先", "学生干部", "学生会", "研究生会", "青年大学习", "智慧团建",
    ),
    "activity": (
        "讲座", "报告会", "沙龙", "比赛", "大赛", "赛事", "竞赛", "邀请赛", "文艺", "晚会",
        "展览", "展映", "音乐节", "运动会", "社团", "招新", "志愿", "公益", "实践",
        "夏令营活动", "开放日", "工作坊", "公开课", "论坛",
    ),
    "admin": (
        "证明", "盖章", "办事", "流程", "手续办理", "校规", "请假", "报修", "宿舍",
        "校园卡", "网费", "邮箱", "报销", "财务", "门禁", "停车", "校医院", "保险",
    ),
    "general": (),
}

# ───────────────────────── 跨智能体边界与交接规则 ─────────────────────────


@dataclass(frozen=True)
class HandoffRule:
    id: str
    scene: str
    owner: str        # 主责领域 key
    handoff_to: tuple[str, ...]   # 需要并行/转交的领域 key；空 = 明确归本域
    note: str


HANDOFF_RULES: tuple[HandoffRule, ...] = (
    HandoffRule(
        "study-vs-career-edu",
        "升学类问题（保研 / 考研 / 留学）",
        "career",
        (),
        "升学政策、推免准备、备考路径归就业域·升学深造；选课、课表、学籍等教务事务归学业域。"
        "问题同时涉及两边时（如“保研对绩点的要求”），以就业域为主、并行检索学业类通知。",
    ),
    HandoffRule(
        "party-vs-career-procedure",
        "毕业档案中的党团材料",
        "career",
        ("party",),
        "三方协议、档案转递、报到证等就业手续归就业域；其中党员组织关系转递的具体操作归党团域。"
        "同时问到两边时按复合意图并行分发。",
    ),
    HandoffRule(
        "activity-vs-career-event",
        "活动归属",
        "activity",
        (),
        "宣讲会、双选会、招聘会、简历门诊等归就业域·就业活动；文娱、讲座、比赛等其余校园活动归活动域。",
    ),
    HandoffRule(
        "career-vs-admin",
        "就业与行政事务",
        "career",
        ("admin",),
        "就业协议、派遣改派归就业域；学校层面证明盖章、请假报修等办事流程归行政域。",
    ),
    HandoffRule(
        "general-fallback",
        "无法归类的问题",
        "general",
        (),
        "寒暄、平台使用、以及其他领域关键词均未命中时路由到通用问答，不做强行分类。",
    ),
    HandoffRule(
        "party-vs-career-project",
        "基层就业项目",
        "career",
        ("party",),
        "三支一扶、西部计划等基层就业项目的招募政策归就业域；作为党团主题教育活动宣传的部分归党团域。",
    ),
)

# ───────────────────────── 受众画像（差异化回答） ─────────────────────────


@dataclass(frozen=True)
class Audience:
    key: str
    name: str
    focus: str


AUDIENCES: dict[str, Audience] = {
    "lowgrade": Audience(
        "lowgrade", "低年级本科生",
        "侧重打牢基础：课程与绩点规划、实习与实践积累、竞赛与社团参与，提示尽早探索方向",
    ),
    "finalyear": Audience(
        "finalyear", "毕业年级",
        "侧重落地节奏：招聘时间线与投递要点、就业手续办理、应届生身份注意事项",
    ),
    "grad": Audience(
        "grad", "研究生",
        "侧重科研与高端岗位：导师与科研训练、校招中的学历优势、实习与论文的平衡",
    ),
    "further_edu": Audience(
        "further_edu", "升学群体",
        "侧重深造路径：推免细则与夏令营时间线、考研备考规划、留学申请材料与语言考试",
    ),
    "default": Audience(
        "default", "同学",
        "给出通用、平衡的回答，并提示可到「身份设置」页完善年级与标签获得更贴合的建议",
    ),
}

# 年级字段 → 受众 key（profile.grade 为入学年份字符串，如 "2024"）
GRADE_SCOPE = {"lowgrade": (1, 2), "finalyear": (3, 4), "grad": (0, 0)}


def audience_for_profile(grade: str | None, role: str | None, tags: str | None) -> str:
    """按身份档案推导受众 key；规则见 docs/intent-routing-module.md 差异化回答一节。"""
    tag_text = (tags or "").strip()
    if any(kw in tag_text for kw in ("考研", "保研", "推免", "留学", "升学")):
        return "further_edu"
    if role and "研究生" in role:
        return "grad"
    if role and "教师" in role:
        return "default"
    if grade and grade.isdigit():
        # 当前是 2026 年秋季学期：入学 2023/2022 及更早的本科生处于毕业学年
        years_in = 2026 - int(grade)
        if years_in >= 3:
            return "finalyear"
        return "lowgrade"
    return "default"


# ───────────────────────── 序列化（供 API 与前端） ─────────────────────────


def taxonomy_payload() -> dict:
    """整体意图体系导出：领域表、就业子意图、交接规则、受众画像。"""
    return {
        "domains": [
            {
                "key": d.key, "name": d.name, "emoji": d.emoji,
                "category": d.category, "intro": d.intro,
                "sub_intents": (
                    [
                        {"key": s.key, "name": s.name, "intro": s.intro}
                        for s in CAREER_SUB_INTENTS.values()
                    ] if d.key == "career" else []
                ),
            }
            for d in DOMAINS.values()
        ],
        "handoff_rules": [
            {
                "id": r.id, "scene": r.scene, "owner": r.owner,
                "owner_name": DOMAINS[r.owner].name,
                "handoff_to": list(r.handoff_to),
                "handoff_to_names": [DOMAINS[k].name for k in r.handoff_to],
                "note": r.note,
            }
            for r in HANDOFF_RULES
        ],
        "audiences": [
            {"key": a.key, "name": a.name, "focus": a.focus}
            for a in AUDIENCES.values()
        ],
    }


def domain_keywords() -> dict[str, tuple[str, ...]]:
    return DOMAIN_KEYWORDS


# ───────────────────────── 查询理解白名单（QU 混合检索） ─────────────────────────
# 单一事实来源：查询理解（小模型/LLM）产出的实体与过滤条件，只允许在这里声明的
# 字段与取值；recognizer 的 sanitize 与 retrieval 的 FilterClause 都引用这里。

# 实体字段：软匹配用（注入改写查询 / 关键词），不直接当 SQL 条件。
ENTITY_FIELDS: tuple[str, ...] = ("college", "major", "degree", "year", "audience")

# 学历与对象人群的枚举取值（白名单）。
ENTITY_DEGREE_VALUES: tuple[str, ...] = ("本科", "硕士", "博士")
ENTITY_AUDIENCE_VALUES: tuple[str, ...] = (
    "新生", "毕业生", "低年级", "研究生", "党员", "团员", "全体",
)

# 硬过滤允许的字段：只能映射到 articles 已有列。
#   category   -> articles.category
#   source     -> articles.source
#   time_range -> articles.publish_time（recent_days 或 start/end）
FILTER_ALLOWED_FIELDS: tuple[str, ...] = ("category", "source", "time_range")

# articles.category 的合法取值（与爬虫 classifier 口径一致）。
VALID_CATEGORIES: tuple[str, ...] = ("学业", "活动", "党团", "就业", "其他")

# 时间窗 recent_days 的合法区间。
TIME_RANGE_MIN_DAYS: int = 1
TIME_RANGE_MAX_DAYS: int = 365
