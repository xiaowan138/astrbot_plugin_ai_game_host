"""猜谜游戏:LLM 出题并担任裁判,离线时使用内置经典谜语库。

流程:
- /game 猜谜 开局出题,玩家直接在群里发答案
- 答对得分(可选自动进入下一题),答错默认静默不打扰群聊,接近答案时主持人会提醒
- /game 提示 获取提示(限次,可配置扣分),/game 答案 认输看答案,/game 下一题 跳到新题
- 单题超时自动公布答案(可选自动续题),空闲太久自动收摊
"""

import asyncio
import re
import time

from astrbot.api import logger

from .. import game_data
from .base import BaseGame, normalize_text

GEN_SYSTEM = (
    "你是猜谜游戏的出题人。请出一道谜题,谜底要简短明确、无争议,内容健康、适合群聊。"
    "只输出 JSON,格式: "
    "{\"type\": \"谜语/字谜/成语谜/脑筋急转弯\", \"question\": \"谜面\", "
    "\"answer\": \"简短谜底\", \"hint\": \"一句不直接泄露答案的提示\"}"
)
JUDGE_SYSTEM = (
    "你是猜谜游戏的裁判。根据谜面和标准答案判断用户的回答是否正确,"
    "意思对、同义表述即算对。只输出 JSON,格式: "
    "{\"correct\": true/false, \"close\": true/false, \"reply\": \"一句话点评(20字内)\"}"
)

_ANSWER_PREFIX = re.compile(
    r"^(?:答案是|答案|谜底是|谜底|就是)\s*[:：]?\s*"
)


def clean_answer(text: str) -> str:
    """剥掉模型答案中的“答案是/谜底是”等前缀和包裹符号。"""
    cleaned = str(text).strip().strip("「」\"'“”").strip()
    cleaned = _ANSWER_PREFIX.sub("", cleaned).strip()
    cleaned = cleaned.strip("「」\"'“”").strip()
    return cleaned.strip("。.") or str(text).strip()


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
        self._llm_judges = 0
        self._wrong_cache: set[str] = set()
        self._prefetched: dict | None = None
        self._prefetch_task: asyncio.Task | None = None

    @property
    def idle_timeout(self) -> float:
        return float(self.cfg("chain_idle_seconds", 600) or 0)

    def _round_seconds(self) -> float:
        """单题时限,0 表示不限时。"""
        try:
            return float(self.cfg("riddle_round_seconds", 600) or 0)
        except (TypeError, ValueError):
            return 600.0

    def _auto_next(self) -> bool:
        return bool(self.cfg("auto_next_riddle", True))

    def _remember_answer(self, answer: str):
        self._recent_answers.append(answer)
        del self._recent_answers[:-20]

    # ---- 出题 ----
    async def _new_riddle(self) -> list[str]:
        riddle = None
        if self._prefetched is not None:
            riddle = self._prefetched
            self._prefetched = None
        if (
            riddle is None
            and self.cfg("use_llm", True)
            and await self.llm.available(self.umo)
        ):
            riddle = await self._llm_riddle()
        if riddle is None:
            riddle = game_data.random_riddle()
        self.riddle = riddle
        self.state = _STATE_PLAYING
        self.hints_used = 0
        self._llm_judges = 0
        self._wrong_cache.clear()
        limit = self._round_seconds()
        self.deadline_ts = time.time() + limit if limit > 0 else 0.0
        self.touch()
        self._schedule_prefetch()
        lines = [f"🧩 新谜题({riddle['type']}):{riddle['q']}"]
        if limit > 0:
            minutes = int(limit) // 60
            seconds = int(limit) % 60
            budget = f"{minutes} 分 {seconds} 秒" if minutes else f"{seconds} 秒"
            lines.append(
                f"直接在群里发答案抢答!时限 {budget},发送 /game 提示 可要提示。"
            )
        else:
            lines.append("直接在群里发答案抢答!不限时,发送 /game 提示 可要提示。")
        return lines

    async def _llm_riddle(self) -> dict | None:
        recent_answers = list(self._recent_answers[-10:])
        if self.riddle:
            recent_answers.append(self.riddle["a"])
        recent = "、".join(recent_answers) or "无"
        difficulty = str(self.cfg("riddle_difficulty", "") or "").strip()
        extra = f"难度:{difficulty}。" if difficulty else ""
        data = await self.llm.chat_json(
            self.umo,
            GEN_SYSTEM,
            f"出一道新谜题,{extra}不要与这些谜底重复: {recent}",
            temperature=1.0,
        )
        if not data:
            return None
        q = str(data.get("question", "")).strip()
        a = clean_answer(str(data.get("answer", "")))
        if not q or not a:
            return None
        return {
            "type": str(data.get("type", "谜语")).strip() or "谜语",
            "q": q,
            "a": a,
            "hint": str(data.get("hint", "")).strip(),
        }

    def _schedule_prefetch(self):
        """后台预生成下一题,减少玩家等待。"""
        if not self.cfg("prefetch_riddle", True):
            return
        if not self.cfg("use_llm", True):
            return
        if self._prefetched is not None:
            return
        if self._prefetch_task is not None and not self._prefetch_task.done():
            return
        try:
            loop = asyncio.get_running_loop()
        except RuntimeError:
            return
        self._prefetch_task = loop.create_task(self._prefetch())

    async def _prefetch(self):
        try:
            if self.finished():
                return
            if not await self.llm.available(self.umo):
                return
            riddle = await self._llm_riddle()
            if riddle and not self.finished():
                self._prefetched = riddle
        except asyncio.CancelledError:
            pass
        except Exception as e:
            logger.debug(f"[ai_game_host] 预生成谜题失败: {e}")

    def close(self):
        if self._prefetch_task is not None and not self._prefetch_task.done():
            self._prefetch_task.cancel()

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

    async def _judge(self, guess: str, sender_id: str,
                     sender_name: str) -> list[str]:
        riddle = self.riddle
        answer = normalize_text(riddle["a"])
        # 本地精确/近似匹配,避免每条消息都调用模型
        correct = guess == answer
        if not correct and len(answer) >= 2 and len(guess) >= 2:
            if len(guess) <= len(answer) + 2 and (
                guess in answer or answer in guess
            ):
                correct = True

        close = False
        reply = ""
        if not correct:
            if guess in self._wrong_cache:
                return self._wrong_reply(sender_id, sender_name)
            if (
                self.cfg("use_llm", True)
                and await self.llm.available(self.umo)
                and self._allow_llm(sender_id)
            ):
                try:
                    budget = int(self.cfg("max_llm_judges_per_riddle", 10) or 0)
                except (TypeError, ValueError):
                    budget = 10
                if budget > 0 and self._llm_judges >= budget:
                    return self._wrong_reply(sender_id, sender_name)
                self._llm_judges += 1
                self.busy = True
                try:
                    await self._notify_thinking()
                    data = await self.llm.chat_json(
                        self.umo,
                        JUDGE_SYSTEM,
                        f"谜面: {riddle['q']}\n标准答案: {riddle['a']}\n"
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
                        self._wrong_cache.add(guess)

        # 判题期间题目可能已被 /game 下一题、/game 答案 或超时替换,
        # 此时旧答案不能参与新题结算
        if self.riddle is not riddle:
            return []

        if not correct and not close:
            return self._wrong_reply(sender_id, sender_name)

        if correct:
            delta, _total = self._award(
                sender_id,
                sender_name,
                int(self.cfg("points_riddle_correct", 10)),
                "riddles",
            )
            self.solved_count += 1
            answer = riddle["a"]
            self._remember_answer(answer)
            lines = [
                f"🎉 恭喜 {self._fmt(sender_name, sender_id)} 答对了!"
                f"答案就是「{answer}」,+{delta} 分"
            ]
            if reply:
                lines[0] += f"\n主持人: {reply}"
            self.riddle = None
            self.state = _STATE_PAUSED
            if self._auto_next():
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

    def _wrong_reply(self, sender_id: str, sender_name: str) -> list[str]:
        if self.cfg("riddle_reply_on_wrong", False):
            return [f"❌ {self._fmt(sender_name, sender_id)} 答错了,再想想~"]
        return []

    # ---- 指令 ----
    async def hint(self, sender_id: str, sender_name: str) -> list[str]:
        if self.riddle is None:
            return ["当前没有进行中的谜题,发送 /game 下一题 出题~"]
        if self.busy:
            return ["⏳ 主持人正在思考,稍等一下再提示~"]
        riddle = self.riddle
        self.touch()
        try:
            max_hints = int(self.cfg("max_hints", 3) or 0)
        except (TypeError, ValueError):
            max_hints = 3
        if max_hints > 0 and self.hints_used >= max_hints:
            return [f"提示次数用完啦(共 {self.hints_used} 次),努力想想吧~"]
        hint_text = riddle.get("hint", "")
        self.touch()
        self.busy = True
        try:
            if (
                not hint_text
                and self.cfg("use_llm", True)
                and await self.llm.available(self.umo)
            ):
                await self._notify_thinking()
                data = await self.llm.chat_json(
                    self.umo,
                    "你是猜谜主持人。给一句提示,不能直接说出谜底。只输出 JSON: {\"hint\": \"...\"}",
                    f"谜面: {riddle['q']}\n谜底: {riddle['a']}",
                    temperature=0.8,
                )
                hint_text = str((data or {}).get("hint", "")).strip()
            if self.riddle is not riddle:
                return []
        finally:
            self.busy = False
        if not hint_text:
            hint_text = "主持人也没想出更好的提示,加油!"
        self.hints_used += 1
        cost = self._charge_hint(sender_id, sender_name)
        limit_text = f"/{max_hints}" if max_hints > 0 else ""
        return [f"💡 提示 {self.hints_used}{limit_text}:{hint_text}{cost}"]

    async def reveal(self, sender_id: str, sender_name: str) -> list[str]:
        if self.riddle is None:
            return ["当前没有进行中的谜题哦~"]
        if self.busy:
            return ["⏳ 主持人正在思考,稍等一下再看答案~"]
        answer = self.riddle["a"]
        self._remember_answer(answer)
        self.riddle = None
        self.state = _STATE_PAUSED
        self.touch()
        return [f"📢 答案是「{answer}」,这题没人猜到~ 发送 /game 下一题 继续。"]

    async def skip(self, sender_id: str, sender_name: str) -> list[str]:
        """下一题:旧题未答出则顺带公布答案。"""
        if self.busy:
            return ["⏳ 主持人正在思考,稍等一下再换题~"]
        lines = []
        if self.riddle is not None:
            self._remember_answer(self.riddle["a"])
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
        if self.deadline_ts > 0:
            sec = int(self.deadline_ts - time.time())
            if sec > 0:
                remain = f" | 剩余 {sec // 60} 分 {sec % 60} 秒"
            else:
                remain = " | 即将超时"
        return (
            f"🧩 猜谜进行中({self.riddle['type']})\n"
            f"当前谜面:{self.riddle['q']}\n"
            f"已用提示:{self.hints_used} | 已答对:{self.solved_count} 题{remain}"
        )

    def summary(self) -> str:
        return f"猜谜共答对 {self.solved_count} 题,积分已记录,发送 /game 排行 查看。"

    async def check_timeout(self, now: float) -> list[str]:
        # 判题/出题期间不处理超时,避免与 LLM 调用并发改题
        if self.busy:
            return []
        # 单题超时:公布答案,按配置自动续题
        if (
            self.state == _STATE_PLAYING
            and self.riddle is not None
            and self.deadline_ts > 0
            and now >= self.deadline_ts
        ):
            answer = self.riddle["a"]
            self._remember_answer(answer)
            self.riddle = None
            self.state = _STATE_PAUSED
            self.touch()
            lines = [f"⏰ 时间到!这题的答案是「{answer}」。"]
            if self._auto_next():
                self.busy = True
                try:
                    lines += ["— 揭晓下一题 —"] + await self._new_riddle()
                finally:
                    self.busy = False
            else:
                lines.append("发送 /game 下一题 继续。")
            return lines
        # 整体空闲超时:收摊(由基类处理并标记结束)
        return await super().check_timeout(now)
