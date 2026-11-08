"""AI 游戏主持人插件。

由 LLM 担任游戏主持人与裁判,内置三个小游戏:
- 成语接龙:与主持人轮流出招,支持同音字接龙与逼停奖励
- 猜谜:自动出题、语义判题、限时抢答、提示救援
- 数字炸弹:不依赖 LLM 的经典猜数游戏

所有游戏按会话隔离,支持跨局积分排行、周榜与总榜;LLM 不可用时自动降级为离线题库。
管理员可按会话关闭/开启游戏。

指令:
- /game 接龙 [开局成语]   开始成语接龙
- /game 猜谜              开始猜谜
- /game 炸弹 [范围]       开始数字炸弹
- /game 提示/答案/下一题/跳过/状态/统计/排行/周榜/总榜/开启/关闭/重置/停
- 快捷指令: /接龙 /猜谜 /炸弹
游戏进行中,群里直接发送对应内容(成语/答案/数字)即可参与。
"""

import asyncio

from astrbot.api import AstrBotConfig, logger
from astrbot.api.event import AstrMessageEvent, MessageChain, filter
from astrbot.api.star import Context, Star, StarTools, register

from . import game_data
from .game_manager import GAME_TYPES, GameManager
from .llm import LLMClient
from .storage import Storage

HELP_TEXT = """🎮 AI 游戏主持人 指令:
/game 接龙 [开局成语] - 成语接龙,接不上主持人的尾巴试试
/game 猜谜 - 主持人出题,群里直接抢答
/game 炸弹 [范围] - 数字炸弹,猜中雷的爆炸
/game 提示 - 要个提示(可能扣分)
/game 答案 - 认输看答案
/game 下一题 - 跳过当前题/换开局
/game 状态 - 查看当前游戏进度
/game 统计 [@某人/用户ID] - 查看自己或他人的战绩与称号
/game 排行 - 本会话积分排行
/game 日榜 - 本会话今日排行
/game 周榜 - 本会话本周排行
/game 总榜 - 所有会话总排行
/game 开启 / 关闭 - 管理员开关本会话游戏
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
_DAY_KEYS = {"日榜", "今日", "daily"}
_WEEK_KEYS = {"周榜", "周排名", "weekly"}
_GLOBAL_KEYS = {"总榜", "总排行", "全服", "global"}
_STAT_KEYS = {"统计", "战绩", "stats", "me", "我的"}
_ON_KEYS = {"开启", "启用", "on", "open"}
_OFF_KEYS = {"关闭", "停用", "off", "close"}
_RESET_KEYS = {"重置", "reset"}
_HELP_KEYS = {"", "help", "h", "帮助"}
# 疑似指令的消息前缀,不作为游戏输入处理(非唤醒前缀的部分)
_CMD_PREFIXES = ("/", "／", "#", "!", "！", "\\", "$")


@register(
    "astrbot_plugin_ai_game_host",
    "xiaowan138",
    "AI 游戏主持人:成语接龙/猜谜/数字炸弹,LLM 出题判题计分,离线题库兜底",
    "v0.3.0",
    "https://github.com/xiaowan138/astrbot_plugin_ai_game_host",
)
class AIGameHostPlugin(Star):
    def __init__(self, context: Context, config: AstrBotConfig):
        super().__init__(context)
        self.config = config
        self.llm = LLMClient(context, config)
        data_dir = StarTools.get_data_dir("astrbot_plugin_ai_game_host")
        extra = game_data.load_extra_idioms(data_dir / "idioms.txt")
        if extra:
            logger.info(f"[ai_game_host] 已加载 {extra} 条扩展成语")
        self.storage = Storage(data_dir)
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
        self.manager.close_all()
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
                await asyncio.sleep(5)
                for umo, msgs in await self.manager.check_timeouts():
                    if not msgs:
                        continue
                    try:
                        await self.context.send_message(
                            umo, MessageChain().message("\n".join(msgs))
                        )
                    except Exception as e:
                        logger.warning(
                            f"[ai_game_host] 超时消息推送到 {umo} 失败: {e}"
                        )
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
        if sub_l in _ON_KEYS:
            yield event.plain_result(self._cmd_toggle(event, umo, True))
            return
        if sub_l in _OFF_KEYS:
            yield event.plain_result(self._cmd_toggle(event, umo, False))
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
        if sub_l in _DAY_KEYS:
            yield event.plain_result(self._fmt_top(umo, "day"))
            return
        if sub_l in _WEEK_KEYS:
            yield event.plain_result(self._fmt_top(umo, "week"))
            return
        if sub_l in _GLOBAL_KEYS:
            yield event.plain_result(self._fmt_top(umo, "global"))
            return
        if sub_l in _STAT_KEYS:
            yield event.plain_result(self._fmt_stat(event, umo, arg))
            return
        if sub_l in _RESET_KEYS:
            yield event.plain_result(self._cmd_reset(event, umo))
            return
        if sub_l not in (
            _HINT_KEYS | _ANSWER_KEYS | _NEXT_KEYS | _STATUS_KEYS
        ):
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
        key = game_key.strip().lower()
        if not self.storage.is_session_enabled(umo):
            yield event.plain_result(
                "本会话游戏已关闭,发送 /game 开启 可恢复。"
            )
            return
        self.llm.clear_error()
        ok, msgs = await self.manager.start(umo, key, arg)
        notice = ""
        # 只有接龙/猜谜依赖模型,数字炸弹不需要离线提醒
        if ok and key not in ("炸弹", "bomb") and self.config.get("use_llm", True):
            if not await self.llm.available(umo):
                notice = (
                    "⚠️ 未检测到可用模型商,已进入离线题库模式"
                    "(判词与出题能力有限)\n"
                )
            elif self.llm.last_error:
                error = str(self.llm.last_error)[:60]
                notice = f"⚠️ 模型调用失败({error}),已回退离线题库\n"
        yield event.plain_result(notice + "\n".join(msgs))

    def _cmd_toggle(self, event: AstrMessageEvent, umo: str, enabled: bool) -> str:
        if not self._is_admin(event):
            return "仅管理员可以开关本会话的游戏哦~"
        if enabled:
            self.storage.set_session_enabled(umo, True)
            return "✅ 本会话游戏已开启,发送 /game 接龙 或 /game 猜谜 开玩!"
        msgs = self.manager.stop(umo)
        self.storage.set_session_enabled(umo, False)
        text = "🛑 本会话游戏已关闭,发送 /game 开启 可恢复。"
        if msgs and "没有进行中" not in msgs[0]:
            text += "\n" + "\n".join(msgs)
        return text

    def _cmd_reset(self, event: AstrMessageEvent, umo: str) -> str:
        if not self._is_admin(event):
            return "仅群管理员可以重置积分哦~"
        count = self.storage.reset(umo)
        return f"🧹 已清空本会话 {count} 位玩家的积分,新的征程开始!"

    def _fmt_top(self, umo: str, scope: str = "session") -> str:
        if scope == "global":
            ranked = self.storage.global_top(10)
            title = "🌍 所有会话总排行"
        elif scope == "day":
            ranked = self.storage.top(umo, 10, scope="day")
            title = "📆 本会话今日排行"
        elif scope == "week":
            ranked = self.storage.top(umo, 10, scope="week")
            title = "📅 本会话本周排行"
        else:
            ranked = self.storage.top(umo, 10)
            title = "🏆 本会话积分排行"
        if not ranked:
            if scope == "global":
                return "还没有任何积分记录,先玩一局吧~"
            if scope == "day":
                return "本会话今天还没有积分记录,先玩一局吧~"
            return "本会话还没有积分记录,先玩一局吧~"
        medal = ["🥇", "🥈", "🥉"]
        lines = [title]
        for i, info in enumerate(ranked):
            icon = medal[i] if i < 3 else f"{i + 1}."
            name = info.get("name") or f"用户{str(info.get('user_id', ''))[-4:]}"
            lines.append(
                f"{icon} {name} —— {info.get('points', 0)} 分"
                f"(猜谜✓{info.get('riddles', 0)} 接龙✓{info.get('chains', 0)}"
                f" 逼停{info.get('chain_wins', 0)} 踩雷{info.get('bombs', 0)})"
            )
        return "\n".join(lines)

    def _fmt_stat(self, event: AstrMessageEvent, umo: str, arg: str = "") -> str:
        uid, sender_name = self._sender(event)
        target = self._target_uid(event, arg)
        if target:
            uid = target
        info = self.storage.stats(umo, uid)
        if not info:
            if target:
                return "没有找到该玩家的战绩,可能还没玩过~"
            return "你还没有战绩,先玩一局吧~"
        name = info.get("name") or (
            sender_name if not target else f"用户{uid[-4:]}"
        )
        badges = []
        if info.get("chain_wins", 0) >= 3:
            badges.append("🛡️ 逼停达人")
        if info.get("riddles", 0) >= 10:
            badges.append("🧠 谜语大师")
        if info.get("chains", 0) >= 20:
            badges.append("🔗 接龙能手")
        if info.get("bombs", 0) >= 3:
            badges.append("💣 排雷反面教材")
        lines = [
            f"📊 {name} 的战绩",
            f"积分:{info.get('points', 0)}"
            f"(今日 {info.get('day_points', 0)} / 本周 {info.get('week_points', 0)})",
            f"猜谜答对:{info.get('riddles', 0)} | "
            f"接龙成功:{info.get('chains', 0)} 步",
            f"逼停主持人:{info.get('chain_wins', 0)} 次 | "
            f"踩雷:{info.get('bombs', 0)} 次",
        ]
        if badges:
            lines.append("称号:" + " ".join(badges))
        return "\n".join(lines)

    @staticmethod
    def _target_uid(event: AstrMessageEvent, arg: str) -> str | None:
        """解析 /game 统计 的目标用户:纯数字 ID 或消息里的 At 段。"""
        arg = arg.strip()
        if arg.isdigit():
            return arg
        try:
            from astrbot.api.message_components import At

            self_id = str(event.get_self_id() or "")
            for seg in event.get_messages():
                qq = str(getattr(seg, "qq", "") or "")
                if (
                    isinstance(seg, At)
                    and qq
                    and qq not in ("all", "0", self_id)
                ):
                    return qq
        except Exception:
            pass
        return None

    @staticmethod
    def _is_admin(event: AstrMessageEvent) -> bool:
        try:
            if event.is_private_chat():
                return True
        except Exception:
            pass
        role = str(getattr(event, "role", "") or "")
        if role in ("admin", "owner", "superuser"):
            return True
        # 平台原生角色:QQ 群主/管理员不一定在 AstrBot admins_id 里
        try:
            raw = getattr(getattr(event, "message_obj", None), "raw_message", None)
            if isinstance(raw, dict):
                sender = raw.get("sender")
            else:
                sender = getattr(raw, "sender", None) if raw is not None else None
            if isinstance(sender, dict):
                sender_role = str(sender.get("role", "") or "")
            else:
                sender_role = str(getattr(sender, "role", "") or "")
            if sender_role in ("admin", "owner"):
                return True
        except Exception:
            pass
        return False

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
        if not self.storage.is_session_enabled(umo):
            return
        # 指令消息在唤醒阶段已被剥掉前缀,用解析参数判断更可靠,
        # 避免把其它插件的四字中文指令当成成语/答案
        if event.get_extra("handlers_parsed_params", {}):
            return
        # 群聊中带唤醒前缀 / @ 的消息按指令处理,不作为游戏输入
        if getattr(event, "is_at_or_wake_command", False) and not event.is_private_chat():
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
            yield event.plain_result("\n".join(msgs))
            event.stop_event()
