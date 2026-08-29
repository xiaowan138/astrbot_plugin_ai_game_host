"""AI 游戏主持人插件。

由 LLM 担任游戏主持人与裁判,内置三个小游戏:
- 成语接龙:与主持人轮流出招,支持同音字接龙与逼停奖励
- 猜谜:自动出题、语义判题、限时抢答、提示救援
- 数字炸弹:不依赖 LLM 的经典猜数游戏

所有游戏按会话隔离,支持跨局积分排行;LLM 不可用时自动降级为离线题库。

指令:
- /game 接龙 [开局成语]   开始成语接龙
- /game 猜谜              开始猜谜
- /game 炸弹 [范围]       开始数字炸弹
- /game 提示/答案/下一题/跳过/状态/停/排行/重置
- 快捷指令: /接龙 /猜谜 /炸弹
游戏进行中,群里直接发送对应内容(成语/答案/数字)即可参与。
"""

import asyncio

from astrbot.api import AstrBotConfig, logger
from astrbot.api.event import AstrMessageEvent, MessageChain, filter
from astrbot.api.star import Context, Star, StarTools, register

from .game_manager import GAME_TYPES, GameManager
from .llm import LLMClient
from .storage import Storage

HELP_TEXT = """🎮 AI 游戏主持人 指令:
/game 接龙 [开局成语] - 成语接龙,接不上主持人的尾巴试试
/game 猜谜 - 主持人出题,群里直接抢答
/game 炸弹 [范围] - 数字炸弹,猜中雷的爆炸
/game 提示 - 要个提示
/game 答案 - 认输看答案
/game 下一题 - 跳过当前题/换开局
/game 状态 - 查看当前游戏进度
/game 排行 - 本会话积分排行
/game 重置 - 清空本会话积分(管理员)
/game 停 - 结束当前游戏
游戏进行中,直接在群里发送成语/答案/数字即可参与!"""

# 各子指令关键词
_START_KEYS = {k.lower() for k in GAME_TYPES}
_STOP_KEYS = {"停", "停止", "结束", "stop", "exit"}
_HINT_KEYS = {"提示", "hint"}
_ANSWER_KEYS = {"答案", "answer"}
_NEXT_KEYS = {"下一题", "next", "跳过", "skip"}
_STATUS_KEYS = {"状态", "status"}
_TOP_KEYS = {"排行", "排名", "top", "rank", "积分"}
_RESET_KEYS = {"重置", "reset"}
_HELP_KEYS = {"", "help", "h", "帮助"}
# 疑似指令的消息前缀,不作为游戏输入处理
_CMD_PREFIXES = ("/", "／", "#", "!", "！", "\\", "$")


@register(
    "astrbot_plugin_ai_game_host",
    "xiaowan138",
    "AI 游戏主持人:成语接龙/猜谜/数字炸弹,LLM 出题判题计分,离线题库兜底",
    "v0.1.0",
    "https://github.com/xiaowan138/astrbot_plugin_ai_game_host",
)
class AIGameHostPlugin(Star):
    def __init__(self, context: Context, config: AstrBotConfig):
        super().__init__(context)
        self.config = config
        self.llm = LLMClient(context)
        self.storage = Storage(StarTools.get_data_dir("astrbot_plugin_ai_game_host"))
        self.manager = GameManager(config, self.storage, self.llm)
        self._loop_task: asyncio.Task | None = None
        # 热重载时 __init__ 运行于已启动的事件循环,直接拉起后台任务;
        # 冷启动时循环尚未就绪,交给 on_astrbot_loaded 生命周期钩子
        try:
            asyncio.get_running_loop()
            self._start_loop_task()
        except RuntimeError:
            pass

    async def terminate(self):
        if self._loop_task and not self._loop_task.done():
            self._loop_task.cancel()
            try:
                await self._loop_task
            except asyncio.CancelledError:
                pass
        self.storage.save()

    @filter.on_astrbot_loaded()
    async def on_loaded(self):
        if self._loop_task is None or self._loop_task.done():
            self._start_loop_task()
            logger.info("AI 游戏主持人: 超时检查循环已随框架启动")

    def _start_loop_task(self):
        if self._loop_task and not self._loop_task.done():
            return
        self._loop_task = asyncio.create_task(self._timeout_loop())

    async def _timeout_loop(self):
        """后台循环:推送游戏超时消息。"""
        while True:
            try:
                await asyncio.sleep(20)
                for umo, msgs in await self.manager.check_timeouts():
                    for text in msgs:
                        try:
                            await self.context.send_message(umo, MessageChain().message(text))
                        except Exception as e:
                            logger.warning(f"[ai_game_host] 超时消息推送到 {umo} 失败: {e}")
            except asyncio.CancelledError:
                break
            except Exception as e:
                logger.error(f"[ai_game_host] 超时检查循环异常: {e}")

    # ==================== 指令入口 ====================

    @filter.command("game")
    async def game_cmd(self, event: AstrMessageEvent, sub: str = "", arg: str = ""):
        """AI 游戏主持人主指令,发送 /game help 查看玩法"""
        async for r in self._dispatch(event, sub, arg):
            yield r

    @filter.command("游戏")
    async def game_cmd_cn(self, event: AstrMessageEvent, sub: str = "", arg: str = ""):
        """/game 的中文别名"""
        async for r in self._dispatch(event, sub, arg):
            yield r

    @filter.command("接龙")
    async def quick_idiom(self, event: AstrMessageEvent, arg: str = ""):
        """快捷开始成语接龙"""
        async for r in self._start(event, "接龙", arg):
            yield r

    @filter.command("猜谜")
    async def quick_riddle(self, event: AstrMessageEvent, arg: str = ""):
        """快捷开始猜谜"""
        async for r in self._start(event, "猜谜", arg):
            yield r

    @filter.command("炸弹")
    async def quick_bomb(self, event: AstrMessageEvent, arg: str = ""):
        """快捷开始数字炸弹"""
        async for r in self._start(event, "炸弹", arg):
            yield r

    # ==================== 指令分发 ====================

    async def _dispatch(self, event: AstrMessageEvent, sub: str, arg: str):
        umo = event.unified_msg_origin
        sub_l = sub.lower().strip()
        arg = arg.strip()

        if sub_l in _HELP_KEYS:
            yield event.plain_result(HELP_TEXT)
            return
        if sub_l in _START_KEYS:
            async for r in self._start(event, sub, arg):
                yield r
            return

        game = self.manager.get_active(umo)
        if sub_l in _STOP_KEYS:
            for msg in self.manager.stop(umo):
                yield event.plain_result(msg)
            return
        if sub_l in _TOP_KEYS:
            yield event.plain_result(self._fmt_top(umo))
            return
        if sub_l in _RESET_KEYS:
            yield event.plain_result(self._cmd_reset(event, umo))
            return
        if sub_l not in (_HINT_KEYS | _ANSWER_KEYS | _NEXT_KEYS
                         | _STATUS_KEYS):
            yield event.plain_result(
                f"不认识的子指令「{sub}」,发送 /game help 查看玩法~"
            )
            return

        # 以下指令需要会话内有进行中的游戏
        if game is None:
            yield event.plain_result(
                "当前没有进行中的游戏哦~ 发送 /game 接龙、/game 猜谜 或 /game 炸弹 开一局!"
            )
            return
        uid, name = self._sender(event)
        game.touch()
        if sub_l in _HINT_KEYS:
            for msg in await game.hint(uid, name):
                yield event.plain_result(msg)
        elif sub_l in _ANSWER_KEYS:
            for msg in await game.reveal(uid, name):
                yield event.plain_result(msg)
            if game.finished():
                self.manager.drop(umo)
        elif sub_l in _NEXT_KEYS:
            for msg in await game.skip(uid, name):
                yield event.plain_result(msg)
        elif sub_l in _STATUS_KEYS:
            yield event.plain_result(game.status())
        else:  # 理论上不可达,保险提示
            yield event.plain_result(
                f"不认识的子指令「{sub}」,发送 /game help 查看玩法~"
            )

    async def _start(self, event: AstrMessageEvent, game_key: str, arg: str):
        umo = event.unified_msg_origin
        ok, msgs = await self.manager.start(umo, game_key.strip().lower(), arg)
        for i, msg in enumerate(msgs):
            # 首条消息前附加离线模式提醒
            if i == 0 and ok and self.config.get("use_llm", True) and not self.llm.available():
                msg = "⚠️ 未检测到可用模型商,已进入离线题库模式(判词与出题能力有限)\n" + msg
            yield event.plain_result(msg)

    def _cmd_reset(self, event: AstrMessageEvent, umo: str) -> str:
        is_private = False
        try:
            is_private = bool(event.is_private_chat())
        except Exception:
            pass
        role = str(getattr(event, "role", "") or "")
        if not is_private and role and role not in ("admin", "owner", "superuser"):
            return "仅群管理员可以重置积分哦~"
        count = self.storage.reset(umo)
        return f"🧹 已清空本会话 {count} 位玩家的积分,新的征程开始!"

    def _fmt_top(self, umo: str) -> str:
        ranked = self.storage.top(umo, 10)
        if not ranked:
            return "本会话还没有积分记录,先玩一局吧~"
        medal = ["🥇", "🥈", "🥉"]
        lines = ["🏆 本会话积分排行"]
        for i, info in enumerate(ranked):
            icon = medal[i] if i < 3 else f"{i + 1}."
            lines.append(f"{icon} {info['name']} —— {info['points']} 分"
                         f"(谜题✗{info.get('riddles', 0)} 接龙✓{info.get('chains', 0)})")
        return "\n".join(lines)

    @staticmethod
    def _sender(event: AstrMessageEvent) -> tuple[str, str]:
        try:
            uid = str(event.get_sender_id() or "")
        except Exception:
            uid = ""
        try:
            name = str(event.get_sender_name() or "").strip()
        except Exception:
            name = ""
        return uid, name

    # ==================== 游戏输入监听 ====================

    @filter.event_message_type(filter.EventMessageType.ALL)
    async def on_message(self, event: AstrMessageEvent):
        """游戏进行中拦截普通消息作为游戏输入。

        仅当游戏真正响应了该消息时才 stop_event;
        与游戏无关的群聊静默放行,不影响其它插件(如群管审核)。
        """
        umo = event.unified_msg_origin
        if not umo or self.manager.get_active(umo) is None:
            return
        text = str(event.message_str or "").strip()
        if not text or text.startswith(_CMD_PREFIXES):
            return
        uid, name = self._sender(event)
        if not uid:
            return
        try:
            self_id = str(event.get_self_id() or "")
        except Exception:
            self_id = ""
        if uid == self_id:  # 忽略机器人自己的消息
            return
        handled, msgs = await self.manager.route_text(umo, text, uid, name)
        if msgs:
            for msg in msgs:
                yield event.plain_result(msg)
            event.stop_event()
