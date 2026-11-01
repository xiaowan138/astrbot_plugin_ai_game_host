"""游戏基类与公共工具。"""

import re
import time


def normalize_text(text: str) -> str:
    """规整用户输入: 全角转半角、去空白与常见标点,用于答案比对。"""
    if not text:
        return ""
    # 全角字符平移到半角
    out = []
    for ch in text:
        code = ord(ch)
        if code == 0x3000:
            code = 0x20
        elif 0xFF01 <= code <= 0xFF5E:
            code -= 0xFEE0
        out.append(chr(code))
    text = "".join(out)
    return re.sub(r"[\s,，.。?？!！:：;；'\"“”‘’()（）【】\[\]~～·]+", "", text)


def is_pure_cjk(text: str) -> bool:
    return bool(text) and all("\u4e00" <= ch <= "\u9fff" for ch in text)


class BaseGame:
    """会话内游戏基类。

    子类实现 start/handle_text/hint/reveal/skip/status/check_timeout 等方法,
    返回值为要回发的文本列表(可为空,空表示静默处理)。
    """

    type_name = "base"
    type_desc = ""

    def __init__(self, manager, umo: str):
        self.manager = manager
        self.umo = umo
        self.config = manager.config
        self.llm = manager.llm
        self.storage = manager.storage
        # LLM 判题期间置忙,避免同会话并发输入导致重复判题
        self.busy = False
        # 游戏是否已终结(超时收摊等),由管理器据此移除
        self._ended = False
        # 最后一次有效活动时间,空闲超时由管理器统一检查
        self.last_active = time.time()
        # 每位玩家最近一次 LLM 判题时间,用于冷却
        self._last_llm_call: dict[str, float] = {}

    # ---- 配置快捷方式 ----
    def cfg(self, key: str, default=None):
        return self.config.get(key, default)

    def touch(self):
        self.last_active = time.time()

    @property
    def idle_timeout(self) -> float:
        """本游戏空闲超时秒数,0 表示不超时。"""
        return 0.0

    @staticmethod
    def _fmt(sender_name: str, sender_id: str) -> str:
        return sender_name or f"用户{sender_id[-4:]}"

    def _award(self, sender_id: str, sender_name: str, delta: int,
               counter_key: str | None = None) -> tuple[int, int]:
        """加减分并计数,返回 (本次增量, 变动后总分)。"""
        counters = {counter_key: 1} if counter_key else {}
        total = self.storage.add_points(
            self.umo, sender_id, sender_name, delta, **counters
        )
        return delta, total

    def _allow_llm(self, sender_id: str) -> bool:
        """同一玩家的 LLM 判题冷却,避免刷屏烧模型额度。"""
        try:
            seconds = float(self.cfg("guess_cooldown_seconds", 2) or 0)
        except (TypeError, ValueError):
            seconds = 2.0
        if seconds <= 0:
            return True
        now = time.time()
        last = self._last_llm_call.get(sender_id, 0.0)
        if now - last < seconds:
            return False
        self._last_llm_call[sender_id] = now
        return True

    def _charge_hint(self, sender_id: str, sender_name: str) -> str:
        """提示消耗积分,返回用于拼接的提示文案。"""
        try:
            cost = int(self.cfg("points_hint_cost", 2) or 0)
        except (TypeError, ValueError):
            cost = 0
        if cost <= 0:
            return ""
        before = self.storage.get_points(self.umo, sender_id)
        after = self.storage.add_points(self.umo, sender_id, sender_name, -cost)
        actual = max(0, before - after)
        if actual <= 0:
            return "(积分不足,这次免费)"
        return f"(-{actual} 分)"

    async def _notify_thinking(self) -> None:
        """可选的“主持人思考中”占位提示。"""
        if not self.cfg("thinking_notice", False):
            return
        try:
            from astrbot.api.event import MessageChain

            await self.llm.context.send_message(
                self.umo, MessageChain().message("🤔 主持人思考中…")
            )
        except Exception:
            pass

    # ---- 子类接口 ----
    async def start(self, arg: str) -> list[str]:
        raise NotImplementedError

    async def handle_text(self, text: str, sender_id: str, sender_name: str) -> list[str]:
        """处理普通消息输入;返回空列表表示与本游戏无关(静默)。"""
        return []

    async def hint(self, sender_id: str, sender_name: str) -> list[str]:
        return [f"「{self.type_name}」没有提示可给哦~"]

    async def reveal(self, sender_id: str, sender_name: str) -> list[str]:
        return [f"「{self.type_name}」没有可公布的答案哦~"]

    async def skip(self, sender_id: str, sender_name: str) -> list[str]:
        return [f"「{self.type_name}」不支持跳过哦~"]

    def status(self) -> str:
        return f"当前游戏:{self.type_name}"

    def summary(self) -> str:
        """结束时的结算文案。"""
        return f"「{self.type_name}」游戏结束。"

    def finished(self) -> bool:
        """True 表示游戏已自然结束,管理器应将其移除。"""
        return self._ended

    def close(self) -> None:
        """游戏被移除时释放后台任务,默认无需处理。"""
        return None

    async def check_timeout(self, now: float) -> list[str]:
        """空闲/单题超时检查,返回需要推送的消息;默认按空闲超时收摊。"""
        limit = self.idle_timeout
        if limit <= 0:
            return []
        if now - self.last_active < limit:
            return []
        self._ended = True
        return [f"⏰ 大家太久没动静,{self.type_name}自动收摊啦~", self.summary()]
