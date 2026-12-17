"""就业域分域知识入库脚本（个人工作规划表第 5-6 周任务）

把就业部资料整理稿（保研专访 / 就业风向标 / 就业质量报告要点 / 就业部周报 /
简历门诊 / 宣讲双选会）直接写入 articles 表：
- sub_intent 字段即"分域标注"，正式入库时保留该字段便于溯源
- URL 去重与内容 SHA-256 去重，可重复执行（幂等）
- 挂订阅派发（SAVEPOINT 隔离），与 import_csv / BaseSpider 行为一致

用法：
    python -m scripts.import_career_knowledge
    python -m scripts.import_career_knowledge --dry-run   # 只看不写
"""
from __future__ import annotations

import argparse
import asyncio
import hashlib
import json
from datetime import datetime
from pathlib import Path

from loguru import logger
from sqlalchemy import select

from app.database import AsyncSessionLocal
from app.models import Article
from app.services import subscription as subscription_svc

SEEDS_FILE = Path(__file__).resolve().parent.parent / "seeds" / "career_knowledge.json"


async def import_items(dry_run: bool) -> None:
    data = json.loads(SEEDS_FILE.read_text(encoding="utf-8"))
    items = data["items"]
    logger.info(f"📚 就业域知识种子：{len(items)} 条，来源标记 {data['meta']['source']}")

    inserted = skipped = 0
    async with AsyncSessionLocal() as session:
        for i, item in enumerate(items, 1):
            url = f"https://career.zhiyuan.local/{item['sub_intent']}/{i:03d}"
            content_hash = hashlib.sha256(
                (item["title"] + item["content"]).encode("utf-8")
            ).hexdigest()

            exists = await session.execute(
                select(Article.id).where(Article.source_url == url)
            )
            if exists.scalar_one_or_none() is not None:
                skipped += 1
                continue

            publish = datetime.fromisoformat(item["publish_time"])
            article = Article(
                source=data["meta"]["source"],
                source_url=url,
                title=item["title"],
                content=item["content"],
                category=item["category"],
                publish_time=publish,
                content_hash=content_hash,
            )
            session.add(article)
            await session.flush()

            if not dry_run:
                # 订阅派发：SAVEPOINT 隔离，理由同 import_csv（第二条入库路径）
                try:
                    async with session.begin_nested():
                        await subscription_svc.fanout_new_article(session, article)
                except Exception as e:  # noqa: BLE001
                    logger.exception(f"订阅派发失败 article_id={article.id}: {e}")
            inserted += 1
            logger.info(f"[{i}/{len(items)}] ✅ [{item['category']}/{item['sub_intent']}] {item['title'][:36]}")

        if dry_run:
            await session.rollback()
        else:
            await session.commit()

    logger.success(f"📊 入库 {inserted} 条，跳过 {skipped} 条（URL 已存在）")


def main() -> None:
    parser = argparse.ArgumentParser(description="就业域分域知识入库")
    parser.add_argument("--dry-run", action="store_true", help="只检查不写入")
    args = parser.parse_args()
    asyncio.run(import_items(args.dry_run))


if __name__ == "__main__":
    main()
