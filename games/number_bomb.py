"""数字炸弹:经典群小游戏,不依赖 LLM。

主持人在 1-N 内随机埋一颗"雷",玩家轮流猜数字缩小范围,
猜中雷的人爆炸扣分,可选自动开新局。
"""

import random

from .base import BaseGame, normalize_text

FW_DIGITS = str.maketrans("０１２３４５６７８９", "0123456789")


class NumberBomb(BaseGame):
    type_name = "数字炸弹"
    type_desc = "在范围内猜数字,猜中雷的爆炸"

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.max_hi = self._range_from_config()
        self.lo = 1
        self.hi = self.max_hi
        self.target = random.randint(self.lo, self.hi)
        self.guess_count = 0
        self.last_guesser: tuple[str, str] | None = None  # (id, name)
        self.consecutive_guesses = 0
        self.exploded = False

    @property
    def idle_timeout(self) -> float:
        return float(self.cfg("chain_idle_seconds", 600) or 0)

    def _range_from_config(self) -> int:
        value = self.cfg("bomb_range", 100)
        if value is None:
            value = 100
        try:
            value = int(value)
        except (TypeError, ValueError):
            value = 100
        return max(2, value)

    def _reset_round(self):
        self.lo = 1
        self.hi = self.max_hi
        self.target = random.randint(self.lo, self.hi)
        self.guess_count = 0
        self.last_guesser = None
        self.consecutive_guesses = 0
        self.touch()

    async def start(self, arg: str) -> list[str]:
        arg = normalize_text(arg)
        note = ""
        if arg:
            if arg.isdigit() and 10 <= int(arg) <= 100000:
                self.max_hi = int(arg)
            else:
                note = (
                    f"范围「{arg}」不合法(需 10~100000),"
                    f"已使用默认 1~{self.max_hi}。\n"
                )
        self._reset_round()
        return [
            note + f"💣 数字炸弹开始!我心里埋了一颗雷(1~{self.hi} 之间)。",
            "轮流发数字猜,范围会越来越小,猜中雷的人当场爆炸并扣分!",
            f"当前范围:[{self.lo}, {self.hi}],请开始你的表演~",
        ]

    async def handle_text(self, text: str, sender_id: str, sender_name: str) -> list[str]:
        guess = normalize_text(text).translate(FW_DIGITS)
        # 只把纯数字消息当作猜数,其余消息静默放行
        if not guess.isdigit():
            return []
        num = int(guess)
        self.touch()
        if num < self.lo or num > self.hi:
            return [f"{num} 不在范围里,请在 [{self.lo}, {self.hi}] 之间猜~"]
        try:
            limit = int(self.cfg("bomb_max_consecutive", 5) or 0)
        except (TypeError, ValueError):
            limit = 5
        if (
            limit > 0
            and self.last_guesser is not None
            and self.last_guesser[0] == sender_id
            and self.consecutive_guesses >= limit
        ):
            return [
                f"⏸️ {self._fmt(sender_name, sender_id)} 已经连续猜了 "
                f"{limit} 次,换个人来吧~"
            ]
        if self.last_guesser is not None and self.last_guesser[0] == sender_id:
            self.consecutive_guesses += 1
        else:
            self.consecutive_guesses = 1
        self.last_guesser = (sender_id, sender_name)
        self.guess_count += 1
        if num == self.target:
            penalty = int(self.cfg("points_bomb_penalty", 5))
            total = self.storage.add_points(
                self.umo, sender_id, sender_name, -penalty, bombs=1
            )
            rounds = self.guess_count
            lines = [
                f"💥 轰——!{self._fmt(sender_name, sender_id)} 踩雷了!"
                f"雷就是 {self.target}!扣 {penalty} 分(剩余 {total} 分)",
                f"共猜了 {rounds} 轮。",
            ]
            if self.cfg("auto_next_bomb", True):
                self._reset_round()
                lines.append(f"🔄 自动开新局!范围 [1, {self.hi}],继续猜~")
            else:
                self.exploded = True
                lines.append("发送 /game 炸弹 开新局!")
            return lines
        # 更新范围
        if num < self.target:
            self.lo = num + 1
        else:
            self.hi = num - 1
        return [f"😰 好险,{num} 不是雷!范围缩小到 [{self.lo}, {self.hi}]"]

    async def hint(self, sender_id: str, sender_name: str) -> list[str]:
        parity = "奇数" if self.target % 2 else "偶数"
        cost = self._charge_hint(sender_id, sender_name)
        return [f"💡 悄悄告诉你:雷是一个{parity}数~{cost}"]

    async def reveal(self, sender_id: str, sender_name: str) -> list[str]:
        self.exploded = True
        return [f"📢 雷在 {self.target},这局不算,游戏结束~"]

    async def skip(self, sender_id: str, sender_name: str) -> list[str]:
        self._reset_round()
        return [f"🔄 换一颗雷!新范围 [1, {self.hi}],继续猜~"]

    def status(self) -> str:
        return (
            f"💣 数字炸弹进行中\n"
            f"范围:[{self.lo}, {self.hi}] | 已猜 {self.guess_count} 次"
        )

    def summary(self) -> str:
        return f"数字炸弹共猜了 {self.guess_count} 轮,雷最终在 {self.target}。"

    def finished(self) -> bool:
        return self.exploded or self._ended
