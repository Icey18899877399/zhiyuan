"""导出 chat_logs 真实提问，用于构建盲测集（Gate 0）。

用法：
    python -m scripts.export_logs --limit 200 --out evals/exported_questions.jsonl

输出一行一个 JSON：{question, intent_path, sub_intent, router_mode, count}。
数据库不可达时打印提示并以退出码 2 结束，不抛出堆栈。
"""
from __future__ import annotations

import argparse
import asyncio
import json
from pathlib import Path

from sqlalchemy import func, select

from app.database import AsyncSessionLocal
from app.models import ChatLog


async def export(limit: int, out: Path) -> int:
    try:
        async with AsyncSessionLocal() as session:
            stmt = (
                select(
                    ChatLog.question,
                    ChatLog.intent_path,
                    ChatLog.sub_intent,
                    ChatLog.router_mode,
                    func.count().over().label("total"),
                )
                .order_by(ChatLog.id.desc())
                .limit(limit)
            )
            rows = (await session.execute(stmt)).all()
    except Exception as e:  # noqa: BLE001
        print(f"[export_logs] 数据库不可达，跳过导出：{type(e).__name__}: {e}")
        return 2

    if not rows:
        print("[export_logs] chat_logs 为空，无数据可导出。")
        return 0

    out.parent.mkdir(parents=True, exist_ok=True)
    total = rows[0].total if rows else 0
    with out.open("w", encoding="utf-8") as fh:
        for question, intent_path, sub_intent, router_mode, _ in rows:
            fh.write(
                json.dumps(
                    {
                        "question": question,
                        "intent_path": intent_path,
                        "sub_intent": sub_intent,
                        "router_mode": router_mode,
                    },
                    ensure_ascii=False,
                )
                + "\n"
            )
    print(f"[export_logs] 已导出 {len(rows)} 条（库内共 {total} 条）到 {out}")
    print("[export_logs] 下一步：去重 + 双人标注期望领域/子意图/实体，生成盲测集。")
    return 0


def main() -> None:
    parser = argparse.ArgumentParser(description="导出 chat_logs 提问用于盲测集标注")
    parser.add_argument("--limit", type=int, default=200)
    parser.add_argument("--out", type=Path, default=Path("evals/exported_questions.jsonl"))
    args = parser.parse_args()
    raise SystemExit(asyncio.run(export(args.limit, args.out)))


if __name__ == "__main__":
    main()
