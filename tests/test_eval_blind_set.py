"""盲测集完整性测试。

约束：
- 盲测集与 60 题开发集完全分离（题目文本不得重叠）；
- 每题字段合法：expected_domain 在 DOMAINS 内，expected_sub_intent 在子意图内；
- 规则路由在盲测集上必须仍达到 ≥88%（调参纪律：盲测集只用于验收，不用于改关键词）。
"""
from __future__ import annotations

import json

from app.data import blind_questions_path, eval_questions_path
from app.services.recognizer import rule_classify
from app.services.taxonomy import CAREER_SUB_INTENTS, DOMAINS


def _load(path) -> list[dict]:
    return json.loads(path.read_text(encoding="utf-8"))["questions"]


def _dev_questions() -> list[dict]:
    return _load(eval_questions_path())


def _blind_questions() -> list[dict]:
    return _load(blind_questions_path())


def test_blind_set_has_questions() -> None:
    assert len(_blind_questions()) >= 40


def test_blind_and_dev_disjoint() -> None:
    dev_texts = {q["question"].strip() for q in _dev_questions()}
    for q in _blind_questions():
        assert q["question"].strip() not in dev_texts, f"盲测集与开发集重叠：{q['id']}"


def test_blind_fields_valid() -> None:
    for q in _blind_questions():
        assert q["expected_domain"] in DOMAINS, q["id"]
        sub = q.get("expected_sub_intent")
        if sub is not None:
            assert sub in CAREER_SUB_INTENTS, q["id"]
        if q.get("expected_compound"):
            assert q.get("expected_secondary"), q["id"]


def test_blind_rule_pass_line() -> None:
    passed = 0
    for q in _blind_questions():
        result = rule_classify(q["question"])
        ok = result.primary == q["expected_domain"]
        if q.get("expected_sub_intent"):
            ok = ok and result.sub_intent == q["expected_sub_intent"]
        if q.get("expected_compound"):
            ok = ok and result.compound and bool(
                set(q.get("expected_secondary", [])) & set(result.secondary)
            )
        passed += ok
    accuracy = passed / len(_blind_questions())
    assert accuracy >= 0.88, f"盲测集规则路由准确率 {accuracy:.1%} 低于 88%"
