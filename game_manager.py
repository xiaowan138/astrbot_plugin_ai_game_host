"""游戏管理器:按会话维护唯一进行中的游戏,并统一路由输入与超时检查。"""

import time

from astrbot.api import logger

from .games import IdiomChain, NumberBomb, Riddle
from .games.base import BaseGame
from .llm import LLMClient
from .storage import Storage

# 指令名 -> 游戏类
GAME_TYPES: dict[str, type[BaseGame]] = {
    "接龙": IdiomChain,
    "idiom": IdiomChain,
    "猜谜": Riddle,
    "riddle": Riddle,
    "炸弹": NumberBomb,
    "bomb": NumberBomb,
}


class GameManager:
    def __init__(self, config, storage: Storage, llm: LLMClient):
        self.config = config
        self.storage = storage
        self.llm = llm
        # {unified_msg_origin: 游戏实例},每会话同时只允许一个游戏
        self.games: dict[str, BaseGame] = {}
        # 正在开局(等待 LLM 出题)的会话,防止并发开局创建两个实例
        self._starting: set[str] = set()

    def get_active(self, umo: str) -> BaseGame | None:
        return self.games.get(umo)

    def active_desc(self, umo: str) -> str | None:
        game = self.games.get(umo)
        return f"{game.type_name}" if game else None

    async def start(self, umo: str, game_key: str, arg: str = "") -> tuple[bool, list[str]]:
        """在会话内开启游戏。已有游戏时返回 False 与提示。"""
        game_cls = GAME_TYPES.get(game_key)
        if game_cls is None:
            return False, [f"没有「{game_key}」这个游戏,可选: 接龙 / 猜谜 / 炸弹"]
        existing = self.games.get(umo)
        if existing is not None:
            return False, [
                f"当前会话已有进行中的「{existing.type_name}」。",
                "可先发送 /game 停 结束它,或发送 /game 状态 查看进度。",
            ]
        if umo in self._starting:
            return False, ["🎬 正在开局,请稍候再试~"]
        self._starting.add(umo)
        try:
            game = game_cls(self, umo)
            msgs = await game.start(arg)
            self.games[umo] = game
        finally:
            self._starting.discard(umo)
        return True, msgs

    def stop(self, umo: str) -> list[str]:
        """手动结束会话游戏,返回结算消息。"""
        game = self.games.pop(umo, None)
        if game is None:
            return ["当前没有进行中的游戏哦~"]
        game.close()
        return [f"🛑 「{game.type_name}」已结束。", game.summary()]

    def drop(self, umo: str):
        """游戏自然结束后由管理器移除(不产生消息)。"""
        game = self.games.pop(umo, None)
        if game is not None:
            game.close()

    def close_all(self):
        """插件卸载时释放所有游戏的后台任务。"""
        for game in list(self.games.values()):
            game.close()
        self.games.clear()

    async def route_text(self, umo: str, text: str,
                         sender_id: str, sender_name: str) -> tuple[bool, list[str]]:
        """把普通消息路由给会话内进行中的游戏。

        返回 (是否命中游戏, 回发消息列表);未命中或被静默忽略时不产生消息,
        不拦截事件,避免影响其它插件(如群管审核)的正常工作。
        """
        game = self.games.get(umo)
        if game is None:
            return False, []
        try:
            msgs = await game.handle_text(text, sender_id, sender_name)
        except Exception as e:
            logger.error(f"[ai_game_host] {game.type_name} 处理消息异常: {e}")
            return True, []
        if game.finished():
            self.drop(umo)
        return True, msgs

    async def check_timeouts(self) -> list[tuple[str, list[str]]]:
        """遍历所有活跃游戏做超时检查,返回 (会话, 消息) 列表。"""
        now = time.time()
        pushes: list[tuple[str, list[str]]] = []
        for umo, game in list(self.games.items()):
            try:
                msgs = await game.check_timeout(now)
            except Exception as e:
                logger.error(f"[ai_game_host] {game.type_name} 超时检查异常: {e}")
                continue
            if msgs:
                pushes.append((umo, msgs))
            if game.finished():
                self.drop(umo)
        return pushes
