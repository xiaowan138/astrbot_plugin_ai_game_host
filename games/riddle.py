"""猜谜游戏:LLM 出题并担任裁判,离线时使用内置经典谜语库。

流程:
- /game 猜谜 开局出题,玩家直接在群里发答案
- 答对得分(可选自动进入下一题),答错默认静默不打扰群聊,接近答案时主持人会提醒
- /game 提示 获取提示(限次),/game 答案 认输看答案,/game 下一题 跳到新题
- 单题超时自动公布答案并暂停,空闲太久自动收摊
"""

import time


from .. import game_data
from .base import BaseGame, normalize_text

GEN_SYSTEM = (
    "你是猜谜游戏的出题人。请出一道谜题,谜底要简短明确、无争议。"
    "只输出 JSON,格式: "
    "{\"type\": \"谜语/字谜/成语谜/脑筋急转弯\", \"question\": \"谜面\", "
    "\"answer\": \"简短谜底\", \"hint\": \"一句不直接泄露答案的提示\"}"
)
JUDGE_SYSTEM = (
    "你是猜谜游戏的裁判。根据谜面和标准答案判断用户的回答是否正确,"
    "意思对、同义表述即算对。只输出 JSON,格式: "
    "{\"correct\": true/false, \"close\": true/false, \"reply\": \"一句话点评(20字内)\"}"
)

_STATE_PLAYING = "playing"
_STATE_PAUSED = "paused"   # 本题已揭晓,等待 /game 下一题


class Riddle(BaseGame):
    type_name = "猜谜"
    type_desc = "主持人出谜题,直接发答案抢答"

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.riddle: dict | None = None   # {type,q,a,hint}
        self.state = _STATE_PAUSED
        self.hints_used = 0
        self.deadline_ts = 0.0
        self.solved_count = 0
        self._recent_answers: list[str] = []

    @property
    def idle_timeout(self) -> float:
        return float(self.cfg("chain_idle_seconds", 600) or 0)

    # ---- 出题 ----
    async def _new_riddle(self) -> list[str]:
        riddle = None
        if self.cfg("use_llm", True) and self.llm.available():
            riddle = await self._llm_riddle()
        if riddle is None:
            riddle = game_data.random_riddle()
        self.riddle = riddle
        self.state = _STATE_PLAYING
        self.hints_used = 0
        self.deadline_ts = time.time() + float(self.cfg("riddle_round_seconds", 600) or 0)
        self.touch()
        lines = [f"🧩 新谜题({riddle['type']}):{riddle['q']}"]
        limit = self.cfg("riddle_round_seconds", 600)
        if limit:
            lines.append(f"直接在群里发答案抢答!时限 {int(limit)//60} 分钟,发送 /game 提示 可要提示。")
        else:
            lines.append("直接在群里发答案抢答!发送 /game 提示 可要提示。")
        return lines

    async def _llm_riddle(self) -> dict | None:
        recent = "、".join(self._recent_answers[-10:]) or "无"
        data = await self.llm.chat_json(
            GEN_SYSTEM, f"出一道新谜题,不要与这些谜底重复: {recent}", temperature=1.0,
        )
        if not data:
            return None
        q = str(data.get("question", "")).strip()
        a = str(data.get("answer", "")).strip()
        if not q or not a:
            return None
        return {
            "type": str(data.get("type", "谜语")).strip() or "谜语",
            "q": q,
            "a": a,
            "hint": str(data.get("hint", "")).strip(),
        }

    async def start(self, arg: str) -> list[str]:
        lines = ["🎮 猜谜游戏开始!我来出题,答案直接打在群里~"]
        self.busy = True
        try:
            lines += await self._new_riddle()
        finally:
            self.busy = False
        return lines

    # ---- 抢答 ----
    async def handle_text(self, text: str, sender_id: str, sender_name: str) -> list[str]:
        if self.busy or self.state != _STATE_PLAYING or self.riddle is None:
            return []
        guess = normalize_text(text)
        if not guess or len(guess) > 30:
            return []
        self.touch()
        return await self._judge(guess, sender_id, sender_name)

    async def _judge(self, guess: str, sender_id: str, sender_name: str) -> list[str]:
        answer = normalize_text(self.riddle["a"])
        # 先做本地精确/包含匹配,命中即无需调用 LLM
        correct = guess == answer or (
            len(answer) >= 2 and len(guess) >= 2
            and (guess in answer or answer in guess)
        )
        close = False
        reply = ""
        if not correct and self.cfg("use_llm", True) and self.llm.available():
            self.busy = True
            try:
                data = await self.llm.chat_json(
                    JUDGE_SYSTEM,
                    f"谜面: {self.riddle['q']}\n标准答案: {self.riddle['a']}\n"
                    f"用户回答: {guess}",
                    temperature=0.1,
                )
            finally:
                self.busy = False
            if data is not None:
                correct = bool(data.get("correct"))
                close = bool(data.get("close")) and not correct
                reply = str(data.get("reply", "")).strip()

        if not correct and not close:
            if self.cfg("riddle_reply_on_wrong", False):
                return [f"❌ {self._fmt(sender_name, sender_id)} 答错了,再想想~"]
            return []

        if correct:
            points = self._award(sender_id, sender_name,
                                 int(self.cfg("points_riddle_correct", 10)), "riddles")
            self.solved_count += 1
            self._recent_answers.append(self.riddle["a"])
            lines = [f"🎉 恭喜 {self._fmt(sender_name, sender_id)} 答对了!"
                     f"答案就是「{self.riddle['a']}」,+{points} 分"]
            if reply:
                lines[0] += f"\n主持人: {reply}"
            self.riddle = None
            self.state = _STATE_PAUSED
            if self.cfg("auto_next_riddle", True):
                self.busy = True
                try:
                    lines += ["— 揭晓下一题 —"] + await self._new_riddle()
                finally:
                    self.busy = False
            else:
                lines.append("发送 /game 下一题 继续,或 /game 停 结束。")
            return lines

        # 接近答案,值得提醒一次
        close_line = f"😲 {self._fmt(sender_name, sender_id)} 很接近了!再想想~"
        if reply:
            close_line += f"\n主持人: {reply}"
        return [close_line]

    # ---- 指令 ----
    async def hint(self, sender_id: str, sender_name: str) -> list[str]:
        if self.riddle is None:
            return ["当前没有进行中的谜题,发送 /game 下一题 出题~"]
        self.touch()
        if self.hints_used >= int(self.cfg("max_hints", 3)):
            return [f"提示次数用完啦(共 {self.hints_used} 次),努力想想吧~"]
        max_hints = int(self.cfg("max_hints", 3))
        hint_text = self.riddle.get("hint", "")
        if not hint_text and self.cfg("use_llm", True) and self.llm.available():
            self.busy = True
            try:
                data = await self.llm.chat_json(
                    "你是猜谜主持人。给一句提示,不能直接说出谜底。只输出 JSON: {\"hint\": \"...\"}",
                    f"谜面: {self.riddle['q']}\n谜底: {self.riddle['a']}",
                    temperature=0.8,
                )
                hint_text = str((data or {}).get("hint", "")).strip()
            finally:
                self.busy = False
        if not hint_text:
            hint_text = "主持人也没想出更好的提示,加油!"
        self.hints_used += 1
        return [f"💡 提示 {self.hints_used}/{max_hints}:{hint_text}"]

    async def reveal(self, sender_id: str, sender_name: str) -> list[str]:
        if self.riddle is None:
            return ["当前没有进行中的谜题哦~"]
        answer = self.riddle["a"]
        self._recent_answers.append(answer)
        self.riddle = None
        self.state = _STATE_PAUSED
        self.touch()
        return [f"📢 答案是「{answer}」,这题没人猜到~ 发送 /game 下一题 继续。"]

    async def skip(self, sender_id: str, sender_name: str) -> list[str]:
        """下一题:旧题未答出则顺带公布答案。"""
        lines = []
        if self.riddle is not None:
            self._recent_answers.append(self.riddle["a"])
            lines.append(f"📢 上一题答案是「{self.riddle['a']}」,跳过~")
        self.busy = True
        try:
            lines += await self._new_riddle()
        finally:
            self.busy = False
        return lines

    def status(self) -> str:
        if self.riddle is None:
            return f"🧩 猜谜进行中(等待出题),已答对 {self.solved_count} 题。"
        remain = ""
        if self.deadline_ts:
            sec = int(self.deadline_ts - time.time())
            remain = f" | 剩余 {max(sec, 0)//60} 分 {max(sec, 0)%60} 秒" if sec > 0 else " | 即将超时"
        return (f"🧩 猜谜进行中({self.riddle['type']})\n"
                f"当前谜面:{self.riddle['q']}\n"
                f"已用提示:{self.hints_used} | 已答对:{self.solved_count} 题{remain}")

    def summary(self) -> str:
        return f"猜谜共答对 {self.solved_count} 题,积分已记录,发送 /game 排行 查看。"

    async def check_timeout(self, now: float) -> list[str]:
        # 单题超时:公布答案并暂停
        if (self.state == _STATE_PLAYING and self.riddle is not None
                and self.deadline_ts and now >= self.deadline_ts):
            answer = self.riddle["a"]
            self._recent_answers.append(answer)
            self.riddle = None
            self.state = _STATE_PAUSED
            self.touch()
            return [f"⏰ 时间到!这题的答案是「{answer}」。\n发送 /game 下一题 继续。"]
        # 整体空闲超时:收摊(由基类处理并标记结束)
        return await super().check_timeout(now)
