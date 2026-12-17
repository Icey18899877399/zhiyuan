"""M3 学院就业数据结构化问答

个人工作规划表第 7 周任务：把历年就业质量报告 / 就业台账中的关键指标
（分专业分学历毕业去向落实率、升学率、灵活就业率、重点群体落实率、
主要去向行业与单位）转成可查询的结构化表，使"统计与对照类问题"
不再靠文本检索硬凑，而是直接查表 → 渲染回答。

数据文件 app/data/employment_stats.json 的 rows 统一为扁平结构：
    {year, major, degree, indicator, value, unit, extra}
查询按「指标 → 年份 → 专业 → 学历」逐级收敛：
    - 指标：关键词命中 indicator 的 keywords（含别名）；
    - 年份 / 专业 / 学历：问题中出现的字面值，未给年份默认取最新年份。
查询结果返回 rows + 一段可直接进 LLM / 直接渲染给用户的 markdown 表。
"""
from __future__ import annotations

import json
from dataclasses import dataclass, field
from functools import lru_cache
from pathlib import Path

DATA_FILE = Path(__file__).resolve().parent.parent / "data" / "employment_stats.json"


@dataclass
class EmploymentQueryResult:
    indicator: str | None = None
    matched_years: list[int] = field(default_factory=list)
    matched_majors: list[str] = field(default_factory=list)
    matched_degrees: list[str] = field(default_factory=list)
    rows: list[dict] = field(default_factory=list)
    answer_markdown: str = ""

    @property
    def hit(self) -> bool:
        return bool(self.rows)

    def to_payload(self) -> dict:
        return {
            "indicator": self.indicator,
            "matched_years": self.matched_years,
            "matched_majors": self.matched_majors,
            "matched_degrees": self.matched_degrees,
            "row_count": len(self.rows),
            "markdown": self.answer_markdown,
        }


@lru_cache
def _load_stats() -> dict:
    with open(DATA_FILE, encoding="utf-8") as f:
        return json.load(f)


def known_majors() -> list[str]:
    return list(_load_stats()["majors"])


def known_degrees() -> list[str]:
    return list(_load_stats()["degrees"])


def known_years() -> list[int]:
    return list(_load_stats()["years"])


def _indicator_aliases() -> list[tuple[str, list[str]]]:
    return [
        (ind["name"], ind["aliases"])
        for ind in _load_stats()["indicators"]
    ]


def match_indicator(question: str) -> str | None:
    """指标名匹配：完整指标名或别名命中即返回指标名。"""
    for name, aliases in _indicator_aliases():
        if name in question:
            return name
        for alias in aliases:
            if alias and alias in question:
                return name
    return None


def match_majors(question: str) -> list[str]:
    return [m for m in known_majors() if m in question]


def match_degrees(question: str) -> list[str]:
    return [d for d in known_degrees() if d in question]


def match_years(question: str) -> list[int]:
    """抓 20xx / 21~26 两位年份写法；默认返回最新年份。"""
    import re

    years = set()
    all_years = known_years()
    for m in re.findall(r"20\d{2}", question):
        y = int(m)
        if y in all_years:
            years.add(y)
    return sorted(years) if years else [max(all_years)]


def query_employment_data(question: str) -> EmploymentQueryResult:
    """主入口：从问题中解析指标/年份/专业/学历，查结构化表并渲染 markdown。

    指标是结构化问答的开关：问题里认不出任何指标时不查表（返回空结果），
    避免把不相关问题硬答成一张全表。
    """
    stats = _load_stats()
    indicator = match_indicator(question)
    if indicator is None:
        return EmploymentQueryResult()

    majors = match_majors(question) or None
    degrees = match_degrees(question) or None
    years = match_years(question)

    rows = [
        r for r in stats["rows"]
        if r["indicator"] == indicator
        and (majors is None or r["major"] in majors)
        and (degrees is None or r["degree"] in degrees)
        and r["year"] in years
    ]

    result = EmploymentQueryResult(
        indicator=indicator,
        matched_years=years,
        matched_majors=majors or [],
        matched_degrees=degrees or [],
        rows=rows,
    )
    if rows:
        result.answer_markdown = _render_markdown(rows, stats["meta"])
    return result


def _render_markdown(rows: list[dict], meta: dict) -> str:
    lines = ["| 年份 | 专业 | 学历 | 指标 | 数值 |", "|---|---|---|---|---|"]
    for r in sorted(rows, key=lambda x: (x["indicator"], x["year"], x["major"], x["degree"])):
        value = r["value"]
        unit = r.get("unit", "")
        text = f"{value}{unit}" if isinstance(value, (int, float)) else str(value)
        lines.append(
            f"| {r['year']} | {r['major']} | {r['degree']} | {r['indicator']} | {text} |"
        )
    lines.append("")
    note = meta.get("note", "")
    if note:
        lines.append(f"> 口径说明：{note}")
    return "\n".join(lines)


def employment_data_capability() -> dict:
    """导出当前结构化数据的能力概况（前端展示 / 评测用）。"""
    stats = _load_stats()
    rows = stats["rows"]
    return {
        "indicators": [ind["name"] for ind in stats["indicators"]],
        "majors": stats["majors"],
        "degrees": stats["degrees"],
        "years": stats["years"],
        "row_count": len(rows),
        "is_sample": stats["meta"].get("is_sample", False),
        "note": stats["meta"].get("note", ""),
    }
