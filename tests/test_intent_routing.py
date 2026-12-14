"""M3 意图识别 / 中枢路由测试

覆盖：
- rule_classify：领域识别、就业六子意图、通用兜底、置信度边界
- 复合意图：分句拆分、主责领域取第一子句、次要领域判定
- taxonomy：意图体系完整性（领域/子意图/规则互相对应）
- employment_data：结构化指标查询（指标/年份/专业/学历收敛、渲染）
- 受众画像：audience_for_profile 的年级/角色/标签推导
- LLM 输出解析：_parse_llm_json 容忍围栏与废话
- 60 题评测集：规则路由准确率 ≥ 88%（个人工作规划表指标）
"""
from __future__ import annotations

import pytest

from app.services import employment_data
from app.services.recognizer import (
    _parse_llm_json,
    rule_classify,
    sanitize_entities,
    sanitize_filters,
    split_clauses,
)
from app.services.taxonomy import (
    CAREER_SUB_INTENTS,
    DOMAIN_KEYWORDS,
    DOMAINS,
    audience_for_profile,
    taxonomy_payload,
)

# ───────────────────────── 领域识别 ─────────────────────────


class TestRuleClassify:
    def test_career_job(self) -> None:
        r = rule_classify("最近有哪些校招岗位可以投递？")
        assert r.primary == "career"
        assert r.sub_intent == "job"

    def test_career_further_edu(self) -> None:
        r = rule_classify("保研需要准备什么材料")
        assert r.primary == "career"
        assert r.sub_intent == "further_edu"

    def test_career_data(self) -> None:
        r = rule_classify("网络空间安全专业本科就业率是多少")
        assert r.primary == "career"
        assert r.sub_intent == "data"

    def test_career_procedure(self) -> None:
        r = rule_classify("三方协议什么时候能签")
        assert r.primary == "career"
        assert r.sub_intent == "procedure"

    def test_career_skill(self) -> None:
        r = rule_classify("技术面试一般会问哪些问题")
        assert r.primary == "career"
        assert r.sub_intent == "skill"

    def test_career_event_beats_activity(self) -> None:
        # 宣讲会/职业规划讲座归就业域·就业活动，而不是活动域
        assert rule_classify("这周有哪些企业宣讲会").primary == "career"
        r = rule_classify("职业规划讲座在哪报名")
        assert r.primary == "career"
        assert r.sub_intent == "event"

    def test_study(self) -> None:
        assert rule_classify("下学期的课表什么时候出").primary == "study"

    def test_party(self) -> None:
        assert rule_classify("党课培训什么时候开始").primary == "party"

    def test_activity(self) -> None:
        assert rule_classify("校园歌手大赛什么时候开始").primary == "activity"

    def test_admin(self) -> None:
        assert rule_classify("在读证明去哪里开").primary == "admin"

    def test_general_fallback(self) -> None:
        r = rule_classify("你好呀")
        assert r.primary == "general"
        assert r.confidence == 0.5

    def test_confidence_bounds(self) -> None:
        # 命中越多、越集中，置信度越高且不超过 0.95
        r = rule_classify("三方协议签约和档案转递的具体流程")
        assert 0.55 <= r.confidence <= 0.95


# ───────────────────────── 复合意图 ─────────────────────────


class TestCompoundIntent:
    def test_split_clauses(self) -> None:
        clauses = split_clauses("保研需要准备什么材料？另外党员组织关系怎么转接？")
        assert len(clauses) == 2
        assert clauses[0].startswith("保研")
        assert "组织关系" in clauses[1]

    def test_career_plus_party(self) -> None:
        r = rule_classify("保研需要准备什么材料？另外党员组织关系怎么转接？")
        assert r.compound
        assert r.primary == "career"
        assert "party" in r.secondary
        assert len(r.sub_queries) == 2

    def test_primary_is_first_clause_domain(self) -> None:
        # 主责领域 = 先问的那件事
        r = rule_classify("档案怎么转回生源地？宿舍空调坏了怎么报修？")
        assert r.compound
        assert r.primary == "career"
        assert "admin" in r.secondary

    def test_activity_primary_compound(self) -> None:
        r = rule_classify("讲座报告厅在哪？以及三方协议在哪里领？")
        assert r.compound
        assert r.primary == "activity"
        assert "career" in r.secondary

    def test_single_domain_not_compound(self) -> None:
        # 同一领域里的多个子句不算复合
        r = rule_classify("简历怎么写？面试怎么准备？")
        assert not r.compound
        assert r.primary == "career"


# ───────────────────────── 意图体系完整性 ─────────────────────────


class TestTaxonomy:
    def test_six_domains(self) -> None:
        assert set(DOMAINS) == {"study", "activity", "party", "career", "admin", "general"}

    def test_six_career_sub_intents(self) -> None:
        assert set(CAREER_SUB_INTENTS) == {
            "job", "further_edu", "skill", "procedure", "data", "event",
        }

    def test_every_domain_has_keywords(self) -> None:
        for key, kws in DOMAIN_KEYWORDS.items():
            if key != "general":        # 通用域靠兜底，不靠关键词
                assert kws, f"领域 {key} 缺少关键词表"

    def test_handoff_rules_reference_valid_domains(self) -> None:
        payload = taxonomy_payload()
        valid = set(DOMAINS)
        for rule in payload["handoff_rules"]:
            assert rule["owner"] in valid
            assert set(rule["handoff_to"]) <= valid

    def test_taxonomy_payload_shape(self) -> None:
        payload = taxonomy_payload()
        assert len(payload["domains"]) == 6
        career = next(d for d in payload["domains"] if d["key"] == "career")
        assert len(career["sub_intents"]) == 6
        assert len(payload["audiences"]) >= 4


# ───────────────────────── 结构化就业数据 ─────────────────────────


class TestEmploymentData:
    def test_query_exact_row(self) -> None:
        r = employment_data.query_employment_data("网络空间安全专业2024年本科毕业去向落实率是多少")
        assert r.hit
        assert r.indicator == "毕业去向落实率"
        assert len(r.rows) == 1
        assert r.rows[0]["major"] == "网络空间安全"
        assert r.rows[0]["year"] == 2024

    def test_query_defaults_to_latest_year(self) -> None:
        r = employment_data.query_employment_data("计算机科学与技术本科就业率是多少")
        assert r.hit
        assert all(row["year"] == max(employment_data.known_years()) for row in r.rows)

    def test_query_text_indicator(self) -> None:
        r = employment_data.query_employment_data("2024年网络空间安全硕士主要用人单位有哪些")
        assert r.hit
        assert r.indicator == "主要用人单位"

    def test_no_hit_returns_empty(self) -> None:
        r = employment_data.query_employment_data("食堂几点开门")
        assert not r.hit
        assert r.indicator is None

    def test_markdown_render(self) -> None:
        r = employment_data.query_employment_data("人工智能专业2024年升学率")
        assert "|" in r.answer_markdown
        assert "口径说明" in r.answer_markdown

    def test_capability(self) -> None:
        cap = employment_data.employment_data_capability()
        assert len(cap["indicators"]) >= 6
        assert cap["is_sample"] is True      # 示例口径标记必须显式存在


# ───────────────────────── 受众画像 ─────────────────────────


class TestAudience:
    def test_tag_beats_grade(self) -> None:
        # 明确写了考研/保研标签的，无论年级都按升学群体
        assert audience_for_profile("2022", "学生", "打算考研") == "further_edu"

    def test_graduate_role(self) -> None:
        assert audience_for_profile("2025", "研究生", "") == "grad"

    def test_final_year_undergraduate(self) -> None:
        # 2026 秋：入学 2023 的本科生是大四
        assert audience_for_profile("2023", "学生", "") == "finalyear"

    def test_low_grade(self) -> None:
        assert audience_for_profile("2025", "学生", "") == "lowgrade"

    def test_default(self) -> None:
        assert audience_for_profile(None, None, None) == "default"


# ───────────────────────── LLM 输出解析 ─────────────────────────


class TestParseLlmJson:
    def test_plain_json(self) -> None:
        assert _parse_llm_json('{"primary": "career"}') == {"primary": "career"}

    def test_fenced_json(self) -> None:
        raw = "```json\n{\"primary\": \"study\", \"confidence\": 0.9}\n```"
        assert _parse_llm_json(raw)["primary"] == "study"

    def test_json_with_surrounding_text(self) -> None:
        raw = '识别结果如下：{"primary": "party"} 请查收'
        assert _parse_llm_json(raw)["primary"] == "party"

    def test_invalid_returns_none(self) -> None:
        assert _parse_llm_json("这不是 JSON") is None


# ───────────────────────── 查询理解白名单清洗（QU 混合检索） ─────────────────────────


class TestSanitizeEntities:
    def test_valid_entities_kept(self) -> None:
        raw = {"college": "计算机与网络空间安全学院", "major": "网络空间安全", "degree": "本科", "year": 2024, "audience": "毕业生"}
        out = sanitize_entities(raw)
        assert out == {
            "college": "计算机与网络空间安全学院",
            "major": "网络空间安全",
            "degree": "本科",
            "year": 2024,
            "audience": "毕业生",
        }

    def test_invalid_degree_and_audience_dropped(self) -> None:
        raw = {"degree": "专科", "audience": "外星人", "major": "计算机"}
        out = sanitize_entities(raw)
        assert "degree" not in out
        assert "audience" not in out
        assert out["major"] == "计算机"

    def test_year_out_of_range_dropped(self) -> None:
        assert "year" not in sanitize_entities({"year": 1899})
        assert "year" not in sanitize_entities({"year": 2101})
        assert sanitize_entities({"year": 2026})["year"] == 2026

    def test_non_dict_returns_empty(self) -> None:
        assert sanitize_entities(None) == {}
        assert sanitize_entities("学业") == {}

    def test_string_truncated(self) -> None:
        out = sanitize_entities({"college": "院" * 50})
        assert len(out["college"]) == 32


class TestSanitizeFilters:
    def test_source_filter_kept(self) -> None:
        assert sanitize_filters([{"field": "source", "value": "教务处"}]) == [
            {"field": "source", "value": "教务处"}
        ]

    def test_recent_days_kept(self) -> None:
        assert sanitize_filters([{"field": "time_range", "value": {"recent_days": 30}}]) == [
            {"field": "time_range", "value": {"recent_days": 30}}
        ]

    def test_recent_days_out_of_range_dropped(self) -> None:
        assert sanitize_filters([{"field": "time_range", "value": {"recent_days": 0}}]) == []
        assert sanitize_filters([{"field": "time_range", "value": {"recent_days": 400}}]) == []

    def test_unknown_field_dropped(self) -> None:
        assert sanitize_filters([{"field": "hacker", "value": "x"}]) == []

    def test_category_whitelist(self) -> None:
        assert sanitize_filters([{"field": "category", "value": "就业"}]) == [
            {"field": "category", "value": "就业"}
        ]
        assert sanitize_filters([{"field": "category", "value": "未知"}]) == []


class TestIntentResultQueryPlanFields:
    def test_rule_path_sets_rewritten_query(self) -> None:
        r = rule_classify("最近有哪些校招岗位可以投递？")
        assert r.rewritten_query.strip()
        assert r.entities == {}
        assert r.filters == []

    def test_payload_includes_query_plan(self) -> None:
        r = rule_classify("保研需要准备什么材料")
        payload = r.to_payload()
        assert "rewritten_query" in payload
        assert "entities" in payload
        assert "filters" in payload


# ───────────────────────── 60 题评测集（规划表指标） ─────────────────────────


def _load_eval_questions() -> list[dict]:
    import json

    from app.data import eval_questions_path

    data = json.loads(eval_questions_path().read_text(encoding="utf-8"))
    return data["questions"]


class TestEvalQuestionSet:
    def test_set_has_60_questions(self) -> None:
        assert len(_load_eval_questions()) == 60

    @pytest.mark.parametrize("q", _load_eval_questions(), ids=lambda q: q["id"])
    def test_each_question_routes_correctly(self, q: dict) -> None:
        result = rule_classify(q["question"])
        assert result.primary == q["expected_domain"], (
            f"{q['id']} {q['question']!r} 领域错误："
            f"期望 {q['expected_domain']}，实际 {result.primary}"
        )
        if q.get("expected_sub_intent"):
            assert result.sub_intent == q["expected_sub_intent"], (
                f"{q['id']} 子意图错误：期望 {q['expected_sub_intent']}，"
                f"实际 {result.sub_intent}"
            )

    def test_rule_router_pass_line(self) -> None:
        """规则路由整体准确率 ≥ 88%（个人工作规划表 11-12 周指标）。"""
        questions = _load_eval_questions()
        passed = 0
        for q in questions:
            result = rule_classify(q["question"])
            ok = result.primary == q["expected_domain"]
            if q.get("expected_sub_intent"):
                ok = ok and result.sub_intent == q["expected_sub_intent"]
            if q.get("expected_compound"):
                ok = ok and result.compound and bool(
                    set(q.get("expected_secondary", [])) & set(result.secondary)
                )
            passed += ok
        accuracy = passed / len(questions)
        assert accuracy >= 0.88, f"路由准确率 {accuracy:.1%} 低于 88% 通过线"
