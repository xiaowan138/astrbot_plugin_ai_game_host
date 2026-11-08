"""成语接龙:玩家接主持人的成语,LLM 担任裁判与应战对手。

规则:
- 玩家发送一个四字成语,首字须与上一个成语的尾字相同(可配置允许同音字)
- 判定通过的玩家得分,主持人随后接一个新成语继续
- 主持人接不上时,最后一位玩家获得"逼停"奖励,并自动开新局
- LLM 不可用时降级为离线词库判词与应战
"""


from astrbot.api import logger

from .. import game_data
from .base import BaseGame, is_pure_cjk, normalize_text

JUDGE_SYSTEM = (
    "你是成语接龙游戏的裁判,负责判断玩家给出的词是否为汉语中真实存在的规范四字成语。"
    "谐音字、网络词、人名地名、句子都不算规范成语。"
    "只输出 JSON,格式: {\"is_idiom\": true/false, \"reason\": \"不超过15字的理由\"}"
)
CONTINUE_SYSTEM = (
    "你是成语接龙高手,负责给玩家接龙。给出一个以指定汉字开头的、真实常用的四字成语,"
    "不能是之前用过的。只输出 JSON,格式: {\"idiom\": \"四字成语\"}"
)

_SCORE_STEP = "points_chain_step"
_SCORE_WIN = "points_chain_win"


def _try_pinyin(text: str) -> list[str] | None:
    """尝试取逐字无声调拼音,未安装 pypinyin 时返回 None。"""
    try:
        from pypinyin import lazy_pinyin, Style

        return lazy_pinyin(text, style=Style.NORMAL, errors="ignore")
    except ImportError:
        return None


class IdiomChain(BaseGame):
    type_name = "成语接龙"
    type_desc = "发送四字成语接龙,首字须接上尾巴"

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.current: str | None = None   # 当前待接的成语
        self.used: set[str] = set()       # 本局已用成语(含玩家提交的)
        self.chain_len = 0                # 本局总接龙步数
        self.hints_used = 0               # 本轮提示次数
        self.player_steps: dict[str, list] = {}  # id -> [name, steps]

    @property
    def idle_timeout(self) -> float:
        return float(self.cfg("chain_idle_seconds", 600) or 0)

    # ---- 开局 ----
    async def start(self, arg: str) -> list[str]:
        arg = normalize_text(arg)
        if len(arg) == 4 and is_pure_cjk(arg):
            start = arg
        else:
            start = await self._pick_idiom(required_char=None)
        if not start:
            return ["😅 题库开小差了,稍后再试一次吧!"]
        self._set_current(start)
        self.hints_used = 0
        lines = [
            "🎮 成语接龙开始!",
            "规则:发送一个四字成语,首字要接上一个成语的尾巴"
            + ("(同音也算)" if self.cfg("allow_homophone", True) else "")
            + "。发送 /game 提示 获取救援,/game 停 结束游戏。",
            f"我先抛砖引玉——「{start}」\n请接「{start[-1]}」!",
        ]
        self.touch()
        return lines

    def _set_current(self, idiom: str):
        self.current = idiom
        self.used.add(idiom)

    # ---- 输入处理 ----
    async def handle_text(self, text: str, sender_id: str, sender_name: str) -> list[str]:
        if self.busy or self.current is None:
            return []
        word = normalize_text(text)
        # 只把四字纯中文消息当作接龙尝试,其余群聊静默放行
        if not (len(word) == 4 and is_pure_cjk(word)):
            return []
        self.touch()
        return await self._judge_and_reply(word, sender_id, sender_name)

    async def _judge_and_reply(self, word: str, sender_id: str, sender_name: str) -> list[str]:
        required = self.current[-1]
        if word in self.used:
            return [f"“{word}”这一局已经用过了,换一个吧~"]
        if not self._connects(word, required):
            tip = "同音字也算" if self.cfg("allow_homophone", True) else "要用相同的字"
            return [f"要接「{required}」开头的成语哦({tip})~"]

        self.busy = True
        try:
            is_idiom, reason = await self._check_idiom(word, sender_id)
        finally:
            self.busy = False
        if is_idiom is None:
            # LLM 判题冷却中,静默忽略,避免刷屏与误放行
            return []
        if not is_idiom:
            return [f"“{word}”好像不是成语{reason}。再想想~"]

        # 玩家提交的词也要记入已用词,避免重复提交或主持人重新选到它
        self.used.add(word)
        delta, _total = self._award(
            sender_id, sender_name, int(self.cfg(_SCORE_STEP, 2)), "chains"
        )
        self.chain_len += 1
        record = self.player_steps.setdefault(sender_id, [sender_name, 0])
        record[1] += 1
        lines = [
            f"✅ 「{word}」接得漂亮!{self._fmt(sender_name, sender_id)} +{delta} 分{reason}"
        ]

        # 主持人应战
        self.busy = True
        try:
            reply = await self._pick_idiom(required_char=word[-1], exclude=self.used)
        finally:
            self.busy = False
        if reply:
            self._set_current(reply)
            lines.append(f"轮到我了:「{reply}」\n请接「{reply[-1]}」!")
        else:
            lines.append(self._bot_surrender(sender_id, sender_name))
        return lines

    def _bot_surrender(self, sender_id: str, sender_name: str) -> str:
        """主持人接不上:发奖励并自动开新局。"""
        bonus, total = self._award(
            sender_id, sender_name, int(self.cfg(_SCORE_WIN, 5)), "chain_wins"
        )
        new_start = (
            game_data.random_start_idiom(self.used)
            or game_data.random_start_idiom()
        )
        if not new_start:
            return (
                f"😮 你们太强了,我接不上啦!{self._fmt(sender_name, sender_id)} "
                f"奖励 +{bonus} 分,当前累计 {total} 分!\n"
                "题库词汇已用尽,发送 /game 接龙 开新局~"
            )
        self._set_current(new_start)
        self.chain_len = 0
        self.hints_used = 0
        self.player_steps.clear()
        return (
            f"😮 你们太强了,我接不上啦!{self._fmt(sender_name, sender_id)} "
            f"奖励 +{bonus} 分,当前累计 {total} 分!\n"
            f"不服再战——「{new_start}」,请接「{new_start[-1]}」!"
        )

    # ---- 判定辅助 ----
    def _connects(self, word: str, required: str) -> bool:
        if word[0] == required:
            return True
        if not self.cfg("allow_homophone", True):
            return False
        py = _try_pinyin(word[0] + required)
        if py is None or len(py) < 2:
            return False
        return py[0] == py[1]

    async def _check_idiom(self, word: str, sender_id: str) -> tuple[bool | None, str]:
        """离线词库命中直接放行;否则交给 LLM 裁判。None 表示冷却中应忽略。"""
        if word in game_data.IDIOMS:
            return True, ""
        if self.cfg("use_llm", True) and await self.llm.available(self.umo):
            if not self._allow_llm(sender_id):
                return None, ""
            await self._notify_thinking()
            data = await self.llm.chat_json(
                self.umo,
                JUDGE_SYSTEM,
                f"判断「{word}」是否为规范的四字成语。",
                temperature=0.1,
            )
            if data is not None:
                ok = bool(data.get("is_idiom"))
                reason = str(data.get("reason", "")).strip()
                return ok, (f"({reason})" if reason else "")
        # 离线且词库未收录:默认放行并注明未验证,避免误伤生僻成语
        if self.cfg("offline_strict", False):
            return False, "(离线模式未收录该成语)"
        return True, "(离线模式未验证)"

    async def _pick_idiom(self, required_char: str | None,
                          exclude: set[str] | None = None) -> str | None:
        """让 LLM/词库给一个以 required_char 开头的成语;None 表示开局随机。"""
        if self.cfg("use_llm", True) and await self.llm.available(self.umo):
            if required_char:
                user = (
                    f"请给出一个以「{required_char}」开头的常用四字成语,"
                    f"不要用这些已出现过的: {', '.join(list(exclude or self.used)[-30:]) or '无'}"
                )
            else:
                user = "请给出一个适合开局接龙的常用四字成语,尾字要容易被接上。"
            data = await self.llm.chat_json(
                self.umo, CONTINUE_SYSTEM, user, temperature=0.9
            )
            if data:
                idiom = normalize_text(str(data.get("idiom", "")))
                if len(idiom) == 4 and is_pure_cjk(idiom) and idiom not in self.used:
                    return idiom
                logger.debug(f"[ai_game_host] 接龙出词不合规: {data}")
        # 离线/LLM失败兜底
        if required_char:
            return game_data.pick_idiom_by_first(required_char, exclude or self.used)
        return game_data.random_start_idiom(exclude or self.used)

    # ---- 指令 ----
    async def hint(self, sender_id: str, sender_name: str) -> list[str]:
        if self.current is None:
            return []
        if self.busy:
            return ["⏳ 主持人正在思考,稍等一下再提示~"]
        try:
            max_hints = int(self.cfg("max_chain_hints", 3) or 0)
        except (TypeError, ValueError):
            max_hints = 3
        if max_hints > 0 and self.hints_used >= max_hints:
            return [f"本轮提示次数用完啦(共 {self.hints_used} 次),靠你们自己啦~"]
        current_word = self.current
        required = current_word[-1]
        self.touch()
        self.busy = True
        try:
            suggest = await self._pick_idiom(required_char=required)
        finally:
            self.busy = False
        if self.current != current_word:
            # 提示期间题目已被换掉/收摊,丢弃本次提示
            return []
        if suggest:
            self.hints_used += 1
            cost = self._charge_hint(sender_id, sender_name)
            return [
                f"💡 小声提示:可以用「{suggest}」……不过我只提示,不代打哦~{cost}"
            ]
        return [f"💡 我也想不到「{required}」开头的了,你们赢了!"]

    async def skip(self, sender_id: str, sender_name: str) -> list[str]:
        if self.busy:
            return ["⏳ 主持人正在思考,稍等一下再换题~"]
        new_start = await self._pick_idiom(required_char=None)
        if not new_start:
            return ["😅 题库开小差了,稍后再试一次吧!"]
        self._set_current(new_start)
        self.chain_len = 0
        self.hints_used = 0
        self.player_steps.clear()
        self.touch()
        return [f"🔄 换个开局——「{new_start}」,请接「{new_start[-1]}」!"]

    def status(self) -> str:
        if self.current is None:
            return "成语接龙尚未开局。"
        return (
            f"🎮 成语接龙进行中\n"
            f"当前成语:「{self.current}」(请接「{self.current[-1]}」)\n"
            f"本局步数:{self.chain_len} | 已用词:{len(self.used)} 个\n"
            f"玩家数:{len(self.player_steps)}"
        )

    def summary(self) -> str:
        parts = [f"接龙累计 {self.chain_len} 步,共用了 {len(self.used)} 个成语。"]
        ranked = sorted(self.player_steps.items(), key=lambda kv: kv[1][1], reverse=True)
        if ranked:
            medal = ["🥇", "🥈", "🥉"]
            rows = [
                f"{medal[i] if i < 3 else '▫️'} {info[0]}:{info[1]} 步"
                for i, (_, info) in enumerate(ranked[:3])
            ]
            parts.append("本局排行\n" + "\n".join(rows))
        return "\n".join(parts)

    async def check_timeout(self, now: float) -> list[str]:
        msgs = await super().check_timeout(now)
        if msgs:
            self.current = None
        return msgs
