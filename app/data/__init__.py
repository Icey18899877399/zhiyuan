"""应用内置数据文件（结构化就业数据 / 评测问题集）"""
from pathlib import Path

_DATA_DIR = Path(__file__).resolve().parent


def employment_stats_path() -> Path:
    return _DATA_DIR / "employment_stats.json"


def eval_questions_path() -> Path:
    return _DATA_DIR / "eval_questions.json"
