"""积分数据持久化。

按会话(unified_msg_origin)隔离积分,所有数据存放于 AstrBot 数据目录,
单文件 JSON + 原子写入(先写临时文件再替换),避免进程中断导致数据损坏。
"""

import json
import os
import tempfile
from pathlib import Path

from astrbot.api import logger


class Storage:
    def __init__(self, data_dir: Path):
        self.data_dir = data_dir
        self.file_path = data_dir / "scores.json"
        # scores: {umo: {user_id: {"name": str, "points": int, "riddles": int,
        #                          "chains": int, "chain_wins": int, "bombs": int}}}
        self.scores: dict[str, dict] = {}
        self.load()

    def load(self):
        if not self.file_path.exists():
            return
        try:
            with open(self.file_path, encoding="utf-8") as f:
                data = json.load(f)
            self.scores = data.get("scores", {})
        except (json.JSONDecodeError, OSError):
            # 数据文件损坏时保留空态,不中断插件加载
            self.scores = {}

    def save(self):
        try:
            self.data_dir.mkdir(parents=True, exist_ok=True)
            fd, tmp_path = tempfile.mkstemp(dir=str(self.data_dir), suffix=".tmp")
            with os.fdopen(fd, "w", encoding="utf-8") as f:
                json.dump({"scores": self.scores}, f, ensure_ascii=False, indent=2)
            os.replace(tmp_path, self.file_path)
        except OSError as e:
            logger.warning(f"[ai_game_host] 积分保存失败: {e}")

    # ---- 积分操作 ----

    def _entry(self, umo: str, user_id: str, name: str) -> dict:
        session = self.scores.setdefault(umo, {})
        entry = session.setdefault(user_id, {})
        entry.setdefault("name", name or f"用户{user_id[-4:]}")
        entry.setdefault("points", 0)
        entry.setdefault("riddles", 0)      # 猜对谜语数
        entry.setdefault("chains", 0)       # 接龙成功步数
        entry.setdefault("chain_wins", 0)   # 逼停主持人次数
        entry.setdefault("bombs", 0)        # 踩雷次数
        return entry

    def add_points(self, umo: str, user_id: str, name: str, delta: int,
                   **counters) -> int:
        """加减积分并累计计数器(如 riddles=1),返回变动后的积分。"""
        entry = self._entry(umo, user_id, name)
        entry["points"] += delta
        if entry["points"] < 0:
            entry["points"] = 0
        for key, val in counters.items():
            entry[key] = entry.get(key, 0) + val
        if name:
            entry["name"] = name
        self.save()
        return entry["points"]

    def top(self, umo: str, limit: int = 10) -> list[dict]:
        """本会话积分排行。"""
        session = self.scores.get(umo, {})
        ranked = sorted(session.items(), key=lambda kv: kv[1]["points"], reverse=True)
        return [
            {"user_id": uid, **info}
            for uid, info in ranked[:limit]
            if info["points"] > 0
        ]

    def reset(self, umo: str) -> int:
        """清空本会话积分,返回清除的人数。"""
        count = len(self.scores.get(umo, {}))
        self.scores.pop(umo, None)
        self.save()
        return count
