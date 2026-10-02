"""M3 领域专家 Agent 注册表

从旧版 chat.py 的"一个通用 SYSTEM_PROMPT"升级为每个领域一份专家提示词，
就业域再按六个子意图追加检索策略与作答侧重；并结合用户身份画像
（学院 / 年级 / 标签）做差异化回答（个人工作规划表第 9-10 周任务）。

每个 AgentPrompt 都是纯数据；检索策略 / 画像侧重通过纯函数暴露，便于单测。
"""
from __future__ import annotations

from dataclasses import dataclass

from app.services.taxonomy import (
    AUDIENCES,
    CAREER_SUB_INTENTS,
    DOMAINS,
)


@dataclass(frozen=True)
class AgentPrompt:
    key: str
    name: str
    system_prompt: str
    # 该领域检索时追加给关键词降级路径的加权词（仅 rule 模式检索用，可选）
    retrieval_hints: tuple[str, ...] = ()


BASE_PROMPT = (
    "你是中国传媒大学计算机与网络空间安全学院「智源」校园智能信息平台的"
    "领域专家 Agent。请只使用【参考资料】回答学生问题，做到简洁、准确、有条理；"
    "引用资料时标注 [编号]；资料未覆盖的部分要明确说明"
    "「知识库中暂无相关内容」，不要编造，并建议学生点击来源链接或咨询相关部门核实。"
)

AGENT_PROMPTS: dict[str, AgentPrompt] = {
    "study": AgentPrompt(
        "study", "学业 Agent",
        BASE_PROMPT
        + "\n你是「学业」领域专家，聚焦课程安排、选课退课、考试与成绩、学分与培养方案、"
          "学籍与毕业要求。回答教学事务时注意区分学期与年级口径，涉及具体截止时间必须引用原文。",
    ),
    "activity": AgentPrompt(
        "activity", "活动 Agent",
        BASE_PROMPT
        + "\n你是「活动」领域专家，聚焦讲座论坛、比赛赛事、文娱展览、社团招新等校园活动。"
          "回答时突出时间、地点、报名方式三要素，提醒学生以原文要求为准。",
    ),
    "party": AgentPrompt(
        "party", "党团 Agent",
        BASE_PROMPT
        + "\n你是「党团」领域专家，聚焦党员发展流程、党支部团支部组织生活、党课团课、"
          "主题教育与评优。涉及发展对象条件、材料提交等要求时逐条引用原文，避免转述失真。",
    ),
    "career": AgentPrompt(
        "career", "就业 Agent",
        BASE_PROMPT
        + "\n你是「就业」领域专家，服务升学与就业双渠道：岗位机会、升学深造、求职技能、"
          "就业手续、学院就业数据、就业活动。回答时区分『升学』与『求职』两条线，"
          "统计类问题以【就业数据】卡片为准，不凭印象编数字。",
    ),
    "admin": AgentPrompt(
        "admin", "行政 Agent",
        BASE_PROMPT
        + "\n你是「行政」领域专家，聚焦证明开具、办事流程、校规校纪、后勤保障。"
          "回答办事类问题时按『所需材料 → 办理地点/线上入口 → 办公时间』的结构组织。",
    ),
    "general": AgentPrompt(
        "general", "通用 Agent",
        BASE_PROMPT
        + "\n你是「通用问答」助手。问题与校园信息相关时基于资料回答；"
          "寒暄或超出知识范围时礼貌说明平台定位，并引导学生补充具体问题。",
    ),
}


# ───────────────────────── 就业域子意图作答侧重 ─────────────────────────

SUB_INTENT_FOCUS: dict[str, str] = {
    sub.key: f"当前子意图是「{sub.name}」：{sub.intro}。" for sub in CAREER_SUB_INTENTS.values()
}


def career_system_prompt(sub_intent: str | None) -> str:
    """就业域专家提示词 = 领域底座 + 子意图作答侧重。"""
    base = AGENT_PROMPTS["career"].system_prompt
    if sub_intent and sub_intent in SUB_INTENT_FOCUS:
        return base + "\n" + SUB_INTENT_FOCUS[sub_intent]
    return base


# ───────────────────────── 检索策略 ─────────────────────────


def retrieval_category_for(domain_key: str) -> str | None:
    """领域 → articles.category 检索过滤。"""
    return DOMAINS[domain_key].category


def sub_intent_retrieval_hints(sub_intent: str | None) -> tuple[str, ...]:
    """子意图 → 检索加权词。升学深造跨"学业+就业"两类通知， hints 帮关键词降级路径兜住。"""
    if sub_intent == "further_edu":
        return ("保研", "推免", "考研", "夏令营", "留学", "复试", "拟录取", "绩点", "排名")
    if sub_intent == "procedure":
        return ("三方协议", "档案", "报到证", "派遣", "改派", "户口")
    if sub_intent == "skill":
        return ("简历", "面试", "笔试", "求职")
    if sub_intent == "event":
        return ("宣讲会", "双选会", "招聘会", "简历诊断")
    if sub_intent == "job":
        return ("招聘", "校招", "实习", "岗位")
    return ()


def sub_intent_category_span(sub_intent: str | None) -> tuple[str, ...]:
    """子意图允许跨哪些 articles.category 检索（按顺序尝试，取先非空的一档）。"""
    if sub_intent == "further_edu":
        return ("就业", "学业")     # 升学通知可能挂在任一分类下
    if sub_intent == "procedure":
        return ("就业", "其他")     # 手续类有时归行政
    if sub_intent == "event":
        return ("就业", "活动")
    return ("就业",)


# ───────────────────────── 差异化回答（画像） ─────────────────────────


def audience_prompt_addendum(audience_key: str) -> str:
    """把受众画像注入系统提示词：同一问题，不同身份看到不同重点。"""
    audience = AUDIENCES.get(audience_key, AUDIENCES["default"])
    return (
        f"\n提问者画像：{audience.name}。回答侧重：{audience.focus}。"
        "如资料中的时间节点/条件与该画像高度相关，优先展开；其余背景信息简要带过。"
    )


# 子意图 × 受众的组合提示：升学深造对低年级与毕业年级的侧重天然不同
AUDIENCE_SUB_INTENT_NOTES: dict[tuple[str, str], str] = {
    ("further_edu", "lowgrade"): "对低年级同学，优先讲清『现在可以准备什么』（绩点、竞赛、科研入门）。",
    ("further_edu", "finalyear"): "对毕业年级同学，优先讲清『当下时间线』（推免尾声、考研报名/初试节奏）。",
    ("job", "lowgrade"): "对低年级同学，优先推荐实习与项目积累类机会，说明其对秋招的价值。",
    ("job", "finalyear"): "对毕业年级同学，优先讲投递窗口、网申要点与截止时间。",
    ("procedure", "finalyear"): "对毕业年级同学，给出手续办理顺序建议（先三方后档案）。",
}


def career_audience_note(sub_intent: str | None, audience_key: str) -> str:
    return AUDIENCE_SUB_INTENT_NOTES.get((sub_intent or "", audience_key), "")
