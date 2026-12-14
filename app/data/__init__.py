"""应用内置数据文件（结构化就业数据 / 评测问题集）"""
from pathlib import Path

_DATA_DIR = Path(__file__).resolve().parent


def employment_stats_path() -> Path:
    return _DATA_DIR / "employment_stats.json"


def eval_questions_path() -> Path:
    return _DATA_DIR / "eval_questions.json"


def blind_questions_path() -> Path:
    """盲测集：与 60 题开发集分离，调参期间不得打开（QU 混合检索验收用）。"""
    return _DATA_DIR / "eval_questions_blind.json"
