"""检索质量评测（Gate 0 基线 + PR 4 验收）。

指标：
    - Recall@5：expected_category 是否出现在前 5 条检索结果的 category 中
    - MRR@5：第一个命中 expected_category 的排名的倒数
    - 融合模式分布：hybrid / vector_only / keyword_only / recency

说明：无 ID 级真值的情况下，用 expected_category 作检索代理指标（弱真值）。
数据库不可达或未配置 embedding 时，脚本会在可用范围内给出结果，不抛堆栈。

用法：
    python -m scripts.run_retrieval_eval --questions dev
    python -m scripts.run_retrieval_eval --questions blind --use-query-plan
"""
from __future__ import annotations

import argparse
import asyncio
import json
import time
from pathlib import Path

from app.data import blind_questions_path, eval_questions_path
from app.database import AsyncSessionLocal
from app.services.recognizer import recognize
from app.services.retrieval import FilterClause, search_articles_with_meta

EVALS_DIR = Path("evals")


def _load_questions(name: str) -> list[dict]:
    path = blind_questions_path() if name == "blind" else eval_questions_path()
    return json.loads(path.read_text(encoding="utf-8"))["questions"]


async def run(questions_name: str, use_query_plan: bool, top_k: int) -> int:
    questions = _load_questions(questions_name)
    details = []
    mode_counts: dict[str, int] = {}
    recall_hits = 0
    mrr_sum = 0.0
    scored = 0

    db_error: str | None = None
    async with AsyncSessionLocal() as db:
        for q in questions:
            expected_category = q.get("expected_category")
            if not expected_category:
                continue

            rewritten_query = None
            filters = None
            if use_query_plan:
                intent = await recognize(q["question"])
                rewritten_query = intent.rewritten_query or None
                filters = [
                    clause
                    for f in intent.filters
                    if (clause := FilterClause.from_dict(f)) is not None
                ]

            try:
                refs, meta = await search_articles_with_meta(
                    db,
                    q["question"],
                    top_k=top_k,
                    rewritten_query=rewritten_query,
                    filters=filters,
                )
            except Exception as e:  # noqa: BLE001
                db_error = f"{type(e).__name__}: {e}"
                break

            mode_counts[meta.mode] = mode_counts.get(meta.mode, 0) + 1
            ranked_categories = [r.category for r in refs]
            rank = next(
                (i + 1 for i, c in enumerate(ranked_categories) if c == expected_category),
                None,
            )
            hit = rank is not None
            recall_hits += hit
            mrr_sum += 1.0 / rank if rank else 0.0
            scored += 1
            details.append(
                {
                    "id": q["id"],
                    "question": q["question"],
                    "expected_category": expected_category,
                    "retrieved_categories": ranked_categories,
                    "hit": hit,
                    "rank": rank,
                    "mode": meta.mode,
                }
            )

    print("\n" + "=" * 64)
    print(f"智源检索评测：{questions_name} / use_query_plan={use_query_plan} / top_k={top_k}")
    if db_error:
        print(f"⚠️ 数据库不可用，检索评测未完成：{db_error}")
        print("=" * 64)
        return 2
    if scored == 0:
        print("⚠️ 没有带 expected_category 的题目可测。")
        print("=" * 64)
        return 0
    recall = recall_hits / scored
    mrr = mrr_sum / scored
    print(f"  题目数={scored}  Recall@{top_k}={recall:.1%}  MRR@{top_k}={mrr:.3f}")
    print("-" * 64)
    for mode, count in sorted(mode_counts.items()):
        print(f"  融合模式 {mode:14s} {count:>3} 题")
    print("=" * 64)

    EVALS_DIR.mkdir(exist_ok=True)
    report = {
        "meta": {
            "questions": questions_name,
            "use_query_plan": use_query_plan,
            "top_k": top_k,
            "ran_at": time.strftime("%Y-%m-%d %H:%M:%S"),
        },
        "recall": round(recall, 4),
        "mrr": round(mrr, 4),
        "scored": scored,
        "mode_counts": mode_counts,
        "details": details,
    }
    out = EVALS_DIR / f"retrieval_{time.strftime('%Y%m%d_%H%M%S')}.json"
    out.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    print(f"📄 检索评测报告已写入 {out}")
    return 0


def main() -> None:
    parser = argparse.ArgumentParser(description="检索质量评测")
    parser.add_argument("--questions", choices=["dev", "blind"], default="dev")
    parser.add_argument("--use-query-plan", action="store_true",
                        help="先跑查询理解，再用改写查询与过滤条件检索")
    parser.add_argument("--top-k", type=int, default=5)
    args = parser.parse_args()
    raise SystemExit(asyncio.run(run(args.questions, args.use_query_plan, args.top_k)))


if __name__ == "__main__":
    main()
