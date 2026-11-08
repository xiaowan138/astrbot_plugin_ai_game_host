"""积分数据持久化。

按会话(unified_msg_origin)隔离积分,所有数据存放于 AstrBot 数据目录,
单文件 JSON + 原子写入(先写临时文件再替换),避免进程中断导致数据损坏。
除总分外还记录本周积分、各类玩法计数,以及被管理员关闭游戏的会话列表。
"""

import json
import os
import tempfile
import time
from pathlib import Path

from astrbot.api import logger


def _week_key() -> str:
    """当前自然周标识(周一为一周起点)。"""
    return time.strftime("%Y-%W")


def _day_key() -> str:
    """当前自然日标识。"""
    return time.strftime("%Y-%m-%d")


def _as_int(value, default: int = 0) -> int:
    """容错地把损坏数据转成 int。"""
    try:
        return int(value)
    except (TypeError, ValueError):
        return default


class Storage:
    def __init__(self, data_dir: Path):
        self.data_dir = data_dir
        self.file_path = data_dir / "scores.json"
        # scores: {umo: {user_id: {"name": str, "points": int, "week": str,
        #                          "week_points": int, "day": str,
        #                          "day_points": int, "riddles": int,
        #                          "chains": int, "chain_wins": int, "bombs": int}}}
        self.scores: dict[str, dict] = {}
        # 被管理员关闭游戏的会话
        self.disabled_sessions: set[str] = set()
        self.load()

    def load(self):
        if not self.file_path.exists():
            return
        try:
            with open(self.file_path, encoding="utf-8") as f:
                data = json.load(f)
        except (json.JSONDecodeError, OSError, UnicodeDecodeError):
            # 数据文件损坏时保留空态,不中断插件加载
            self.scores = {}
            self.disabled_sessions = set()
            return
        if not isinstance(data, dict):
            self.scores = {}
            self.disabled_sessions = set()
            return
        scores = data.get("scores", {})
        self.scores = scores if isinstance(scores, dict) else {}
        disabled = data.get("disabled_sessions", [])
        self.disabled_sessions = (
            {str(item) for item in disabled} if isinstance(disabled, list) else set()
        )

    def save(self):
        try:
            self.data_dir.mkdir(parents=True, exist_ok=True)
            fd, tmp_path = tempfile.mkstemp(dir=str(self.data_dir), suffix=".tmp")
            with os.fdopen(fd, "w", encoding="utf-8") as f:
                json.dump(
                    {
                        "scores": self.scores,
                        "disabled_sessions": sorted(self.disabled_sessions),
                    },
                    f,
                    ensure_ascii=False,
                    indent=2,
                )
            os.replace(tmp_path, self.file_path)
        except OSError as e:
            logger.warning(f"[ai_game_host] 积分保存失败: {e}")

    # ---- 积分操作 ----

    def _session(self, umo: str) -> dict:
        """取会话积分表,并修复被损坏的非 dict 节点。"""
        session = self.scores.get(umo)
        if not isinstance(session, dict):
            session = {}
            self.scores[umo] = session
        return session

    def _entry(self, umo: str, user_id: str, name: str) -> dict:
        session = self._session(umo)
        entry = session.get(user_id)
        if not isinstance(entry, dict):
            entry = {}
            session[user_id] = entry
        entry.setdefault("name", name or f"用户{user_id[-4:]}")
        entry.setdefault("points", 0)
        entry.setdefault("week", _week_key())
        entry.setdefault("week_points", 0)
        entry.setdefault("day", _day_key())
        entry.setdefault("day_points", 0)
        entry.setdefault("riddles", 0)      # 猜对谜语数
        entry.setdefault("chains", 0)       # 接龙成功步数
        entry.setdefault("chain_wins", 0)   # 逼停主持人次数
        entry.setdefault("bombs", 0)        # 踩雷次数
        return entry

    def add_points(self, umo: str, user_id: str, name: str, delta: int,
                   **counters) -> int:
        """加减积分并累计计数器(如 riddles=1),返回变动后的总分。"""
        entry = self._entry(umo, user_id, name)
        week = _week_key()
        day = _day_key()
        if entry.get("week") != week:
            entry["week"] = week
            entry["week_points"] = 0
        if entry.get("day") != day:
            entry["day"] = day
            entry["day_points"] = 0
        entry["points"] = max(0, _as_int(entry.get("points", 0)) + delta)
        entry["week_points"] = max(0, _as_int(entry.get("week_points", 0)) + delta)
        entry["day_points"] = max(0, _as_int(entry.get("day_points", 0)) + delta)
        for key, val in counters.items():
            entry[key] = _as_int(entry.get(key, 0)) + val
        if name:
            entry["name"] = name
        self.save()
        return entry["points"]

    def get_points(self, umo: str, user_id: str) -> int:
        """读取某玩家在当前会话的总分。"""
        session = self.scores.get(umo, {})
        if not isinstance(session, dict):
            return 0
        entry = session.get(user_id, {})
        if not isinstance(entry, dict):
            return 0
        return _as_int(entry.get("points", 0))

    def top(self, umo: str, limit: int = 10, scope: str = "total") -> list[dict]:
        """本会话排行,scope 支持 total/week/day。"""
        session = self.scores.get(umo, {})
        if not isinstance(session, dict):
            return []
        week = _week_key()
        day = _day_key()
        ranked: list[tuple[int, str, dict]] = []
        for uid, info in session.items():
            if not isinstance(info, dict):
                continue
            if scope == "week":
                if info.get("week") != week:
                    continue
                score = _as_int(info.get("week_points", 0))
            elif scope == "day":
                if info.get("day") != day:
                    continue
                score = _as_int(info.get("day_points", 0))
            else:
                score = _as_int(info.get("points", 0))
            if score > 0:
                ranked.append((score, uid, info))
        ranked.sort(key=lambda item: item[0], reverse=True)
        result = []
        for score, uid, info in ranked[:limit]:
            item = dict(info)
            item["user_id"] = uid
            item["points"] = score
            result.append(item)
        return result

    def global_top(self, limit: int = 10) -> list[dict]:
        """跨会话总排行,按用户 ID 汇总。"""
        merged: dict[str, dict] = {}
        for session in self.scores.values():
            if not isinstance(session, dict):
                continue
            for uid, info in session.items():
                if not isinstance(info, dict):
                    continue
                points = _as_int(info.get("points", 0))
                if points <= 0:
                    continue
                item = merged.setdefault(
                    uid,
                    {
                        "user_id": uid,
                        "name": info.get("name") or f"用户{uid[-4:]}",
                        "points": 0,
                        "riddles": 0,
                        "chains": 0,
                        "chain_wins": 0,
                        "bombs": 0,
                    },
                )
                item["points"] += points
                for key in ("riddles", "chains", "chain_wins", "bombs"):
                    item[key] += _as_int(info.get(key, 0))
                if info.get("name"):
                    item["name"] = info["name"]
        ranked = sorted(merged.values(), key=lambda x: x["points"], reverse=True)
        return ranked[:limit]

    def stats(self, umo: str, user_id: str) -> dict:
        """某玩家在当前会话的战绩,week/day_points 按当前时间实时判断。"""
        session = self.scores.get(umo, {})
        if not isinstance(session, dict):
            return {}
        info = session.get(user_id)
        if not isinstance(info, dict):
            return {}
        data = dict(info)
        data["week_points"] = (
            _as_int(info.get("week_points", 0))
            if info.get("week") == _week_key()
            else 0
        )
        data["day_points"] = (
            _as_int(info.get("day_points", 0))
            if info.get("day") == _day_key()
            else 0
        )
        return data

    def reset(self, umo: str) -> int:
        """清空本会话积分,返回清除的人数。"""
        session = self.scores.get(umo, {})
        count = len(session) if isinstance(session, dict) else 0
        self.scores.pop(umo, None)
        self.save()
        return count

    # ---- 会话开关 ----

    def set_session_enabled(self, umo: str, enabled: bool):
        if enabled:
            self.disabled_sessions.discard(umo)
        else:
            self.disabled_sessions.add(umo)
        self.save()

    def is_session_enabled(self, umo: str) -> bool:
        return umo not in self.disabled_sessions
