"""就业域路由评测运行器（个人工作规划表第 11-12 周任务）

跑 60 题评测集，输出路由准确率与失分清单：
    python -m scripts.run_eval                     # 规则路由（零 API 依赖，默认）
    python -m scripts.run_eval --mode auto         # 走真实识别链路（LLM 优先 + 规则兜底）
    python -m scripts.run_eval --questions blind   # 在盲测集上评测（Gate 0 / PR 4 验收）

产物：
    - 终端摘要（准确率 / 通过线 / 分类别统计）
    - evals/report_<时间戳>.json：逐题得分 + 失分点 + 整改清单，作为修订台账存档
"""
from __future__ import annotations

import argparse
import asyncio
import json
import time
from pathlib import Path

from loguru import logger

from app.data import blind_questions_path, eval_questions_path
from app.services.recognizer import recognize, rule_classify
from app.services.taxonomy import CAREER_SUB_INTENTS, DOMAINS

EVALS_DIR = Path("evals")
PASS_LINE = 0.88


def load_questions(path: Path | None = None) -> list[dict]:
    source = path or eval_questions_path()
    data = json.loads(source.read_text(encoding="utf-8"))
    return data["questions"], data["meta"]


def judge(q: dict, result) -> tuple[bool, list[str]]:
    """单题判定：返回 (是否通过, 失分原因列表)。"""
    problems: list[str] = []
    if result.primary != q["expected_domain"]:
        problems.append(
            f"领域错误：期望 {q['expected_domain']}({DOMAINS[q['expected_domain']].name})，"
            f"实际 {result.primary}({DOMAINS[result.primary].name})"
        )
    expected_sub = q.get("expected_sub_intent")
    if expected_sub and result.sub_intent != expected_sub:
        sub_name = CAREER_SUB_INTENTS[expected_sub].name
        actual = result.sub_intent and CAREER_SUB_INTENTS[result.sub_intent].name
        problems.append(
            f"子意图错误：期望 {expected_sub}({sub_name})，实际 {result.sub_intent}({actual})"
        )
    if q.get("expected_compound"):
        if not result.compound:
            problems.append("复合意图漏判：期望 compound=true")
        expected_secondary = q.get("expected_secondary") or []
        if expected_secondary and not set(expected_secondary) & set(result.secondary):
            problems.append(
                f"次要领域错误：期望含 {expected_secondary}，实际 {result.secondary}"
            )
    elif result.compound and not q.get("expected_compound", False):
        problems.append(f"复合意图误判：单域题被拆分为 {result.domain_keys()}")
    return not problems, problems


async def run(mode: str, questions_path: Path | None = None) -> int:
    questions, meta = load_questions(questions_path)
    logger.info(f"📋 评测集 v{meta['version']}：{len(questions)} 题，模式={mode}")

    details = []
    passed = 0
    for q in questions:
        if mode == "rule":
            result = rule_classify(q["question"])
        else:
            result = await recognize(q["question"])
        ok, problems = judge(q, result)
        passed += ok
        details.append(
            {
                "id": q["id"],
                "category": q["category"],
                "question": q["question"],
                "expected_domain": q["expected_domain"],
                "expected_sub_intent": q.get("expected_sub_intent"),
                "actual_primary": result.primary,
                "actual_sub_intent": result.sub_intent,
                "actual_compound": result.compound,
                "actual_secondary": result.secondary,
                "confidence": round(result.confidence, 3),
                "passed": ok,
                "problems": problems,
            }
        )

    accuracy = passed / len(questions)
    by_category: dict[str, dict[str, int]] = {}
    for d in details:
        stat = by_category.setdefault(d["category"], {"total": 0, "passed": 0})
        stat["total"] += 1
        stat["passed"] += d["passed"]

    failed = [d for d in details if not d["passed"]]
    print("\n" + "=" * 64)
    print(f"智源路由评测：{passed}/{len(questions)} = {accuracy:.1%}"
          f"（通过线 {PASS_LINE:.0%}，{'✅ 达标' if accuracy >= PASS_LINE else '❌ 未达标'}）")
    print("-" * 64)
    for cat, stat in by_category.items():
        ratio = stat["passed"] / stat["total"]
        print(f"  {cat:10s} {stat['passed']:>2}/{stat['total']:<2} {ratio:>6.0%}")
    if failed:
        print("-" * 64)
        print("失分点（整改清单）：")
        for d in failed:
            print(f"  [{d['id']}] {d['question']}")
            for p in d["problems"]:
                print(f"      - {p}")
    print("=" * 64)

    # 修订台账存档
    EVALS_DIR.mkdir(exist_ok=True)
    report = {
        "meta": {**meta, "mode": mode, "ran_at": time.strftime("%Y-%m-%d %H:%M:%S")},
        "accuracy": round(accuracy, 4),
        "passed": passed,
        "total": len(questions),
        "pass_line": PASS_LINE,
        "by_category": by_category,
        "failed": failed,
        "details": details,
    }
    out = EVALS_DIR / f"report_{time.strftime('%Y%m%d_%H%M%S')}.json"
    out.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    print(f"📄 评测报告已写入 {out}（修订台账）")
    return 0 if accuracy >= PASS_LINE else 1


def main() -> None:
    parser = argparse.ArgumentParser(description="智源路由评测")
    parser.add_argument("--mode", choices=["rule", "auto"], default="rule",
                        help="rule=纯规则基线（默认）；auto=真实链路（LLM 优先）")
    parser.add_argument(
        "--questions", choices=["dev", "blind"], default="dev",
        help="dev=60 题开发集（默认）；blind=盲测集（调参期间禁止使用）",
    )
    args = parser.parse_args()
    questions_path = blind_questions_path() if args.questions == "blind" else None
    exit_code = asyncio.run(run(args.mode, questions_path))
    raise SystemExit(exit_code)


if __name__ == "__main__":
    main()
