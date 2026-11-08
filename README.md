<div align="center">

<img src="logo.png" alt="AI 游戏主持人" width="300"/>

# astrbot_plugin_ai_game_host

**AI 游戏主持人** —— 让大模型当游戏主持人的 AstrBot 小游戏插件

![AstrBot](https://img.shields.io/badge/AstrBot-v4.x-blue)
![Python](https://img.shields.io/badge/Python-3.10+-green)
![状态](https://img.shields.io/badge/状态-开发中%F0%9F%9A%A7-orange)
![License](https://img.shields.io/badge/License-MIT-yellow)

</div>

> [!WARNING]
> 🚧 **本插件仍在开发中**,功能与判题逻辑还在持续打磨,可能存在 Bug 或行为变化。
> 遇到问题欢迎提 [Issue](https://github.com/xiaowan138/astrbot_plugin_ai_game_host/issues) 反馈,升级版本前建议先备份插件数据目录(积分数据)。

内置三个小游戏:**成语接龙**、**猜谜**、**数字炸弹**。LLM 负责出题、判词与陪玩,自动计分排行;未配置模型商时自动降级为离线题库模式,游戏照样能玩。

## ✨ 功能特性

- 🎮 **成语接龙**:与主持人轮流出招,LLM 实时判词(是否真成语/是否接上),支持同音字接龙(需 pypinyin);主持人接不上时玩家获得"逼停"奖励并自动开新局
- 🧩 **猜谜**:LLM 出题(谜语/字谜/成语谜/脑筋急转弯),群里直接抢答,语义判题(意思对即算对),接近答案时主持人会提醒;支持限时、限次提示、自动下一题,并会在后台预生成下一题减少等待
- 💣 **数字炸弹**:经典猜数游戏,轮流猜数字缩小包围圈,猜中雷的当场爆炸扣分,可配置爆炸后自动开新局;支持限制同一人连续猜测次数,防止单刷
- 🏆 **积分体系**:按会话累计积分,跨局持久化;支持本会话排行、**今日排行**、**本周排行**、**跨会话总榜**、个人战绩与称号,可查询他人战绩
- 🛡️ **防刷与成本控制**:LLM 判题冷却、每题判题次数上限、错误答案缓存、接龙提示次数上限、调用超时与重试
- 🎚️ **离线与难度**:离线严格模式可按词库判词;LLM 出题支持难度配置,答案会自动清洗“答案是/谜底是”等前缀
- ⚡ **预生成题目**:猜谜可在后台预生成下一题减少等待,也可按需关闭以节省模型调用
- 🔒 **不打扰群聊**:只响应游戏相关输入(四字成语/数字/抢答内容),无关聊天与其它插件的指令静默放行
- 🔧 **会话管理**:机器人管理员/群主/群管理员可按会话关闭/开启游戏,状态持久化,重装插件不丢
- 🛟 **离线兜底**:模型商不可用/调用失败时自动回退内置题库(348 常用成语 + 37 道经典谜语),并可在数据目录追加自定义成语
- 💡 **提示消耗**:提示可配置扣分,防止无限提示刷答案
- 🤖 **模型兼容**:自动适配 AstrBot 各版本 `text_chat` 签名,支持会话级模型商

## 📦 安装

1. 将本插件放入 AstrBot 的 `data/plugins` 目录(或通过 WebUI 插件市场安装)
2. 在 WebUI「服务 - 模型提供商」中配置并启用任意模型商(AI 判题/出题需要,离线模式可跳过)
3. 在插件配置中按需调整参数

依赖:`pypinyin`(同音字接龙用,未安装时退回同字接龙)。

### 扩展题库

在插件数据目录 `data/plugin_data/astrbot_plugin_ai_game_host/` 下新建 `idioms.txt`,按空格或换行写入四字成语即可追加,重启插件后自动加载。适合补充生僻成语,减少离线模式误判。

## 🎯 使用

游戏按**会话**(群/私聊)隔离,每个会话同一时间进行一个游戏。

```
/game 接龙 [开局成语]   开始成语接龙
/game 猜谜              开始猜谜
/game 炸弹 [范围]       开始数字炸弹(默认 1~100)
/game 提示              要个提示(可配置扣分)
/game 答案              认输看答案
/game 下一题            跳过当前题/换开局
/game 状态              查看当前游戏进度
/game 统计 [@某人/ID]   查看自己或他人的战绩与称号
/game 排行              本会话积分排行
/game 日榜              本会话今日排行
/game 周榜              本会话本周排行
/game 总榜              所有会话总排行
/game 开启              开启本会话游戏(管理员/群主/群管理员)
/game 关闭              关闭本会话游戏(管理员/群主/群管理员)
/game 重置              清空本会话积分(管理员/群主/群管理员)
/game 停                结束当前游戏
/game help              查看帮助
```

快捷指令:`/接龙`、`/猜谜`、`/炸弹`(等价 `/game 接龙` 等),中文别名 `/游戏`。

**开局之后不用打指令**,直接在群里发内容即可参与:

- 接龙:发送一个四字成语,首字接上尾巴(如「一帆风顺」→ 顺水推舟)
- 猜谜:直接发答案抢答
- 炸弹:直接发数字

## ⚙️ 配置项

| 配置 | 说明 | 默认 |
| --- | --- | --- |
| `use_llm` | 启用 AI 出题/判题,失败自动回退离线题库 | `true` |
| `llm_timeout_seconds` | LLM 调用超时(秒) | `15` |
| `llm_max_retries` | LLM 失败重试次数 | `1` |
| `thinking_notice` | 判题前发送“思考中”提示 | `false` |
| `host_style` | 主持人语气风格(幽默风趣/毒舌/温柔可爱) | 幽默风趣 |
| `allow_homophone` | 成语接龙允许同音字接龙 | `true` |
| `offline_strict` | 离线模式严格校验成语(未收录直接判错) | `false` |
| `max_chain_hints` | 接龙每轮最大提示次数,0 不限 | `3` |
| `riddle_round_seconds` | 猜谜单题时限(秒),0 不限时 | `600` |
| `riddle_difficulty` | LLM 出题难度(简单/中等/困难) | `简单` |
| `prefetch_riddle` | 后台预生成下一题 | `true` |
| `max_llm_judges_per_riddle` | 每题最多 LLM 判题次数,0 不限 | `10` |
| `guess_cooldown_seconds` | 同一玩家 LLM 判题冷却(秒),0 关闭 | `2` |
| `chain_idle_seconds` | 游戏闲置自动收摊(秒),0 不自动结束 | `600` |
| `bomb_range` | 数字炸弹范围上限 | `100` |
| `bomb_max_consecutive` | 同一玩家最多连续猜测次数,0 不限 | `5` |
| `auto_next_bomb` | 炸弹爆炸后自动开新局 | `true` |
| `auto_next_riddle` | 猜谜答对/超时后自动出下一题 | `true` |
| `max_hints` | 猜谜每题最大提示次数,0 不限 | `3` |
| `riddle_reply_on_wrong` | 猜谜答错时是否提示(默认静默防刷屏) | `false` |
| `points_hint_cost` | 每次提示消耗积分,0 不扣分 | `2` |
| `points_riddle_correct` | 猜谜答对得分 | `10` |
| `points_chain_step` | 接龙成功每步得分 | `2` |
| `points_chain_win` | 接龙逼停主持人奖励 | `5` |
| `points_bomb_penalty` | 数字炸弹踩雷扣分 | `5` |

## 📁 目录结构

```
astrbot_plugin_ai_game_host/
├── main.py            # 插件入口:指令注册/消息拦截/超时循环
├── game_manager.py    # 游戏管理器:会话隔离/输入路由/超时检查
├── games/
│   ├── base.py        # 游戏基类与公共工具
│   ├── idiom_chain.py # 成语接龙
│   ├── riddle.py      # 猜谜
│   └── number_bomb.py # 数字炸弹
├── llm.py             # LLM 调用封装(超时/重试/缓存/多版本签名兼容)
├── game_data.py       # 内置离线题库(成语/谜语)与扩展题库加载
├── storage.py         # 积分持久化(排行/周榜/会话开关)
├── metadata.yaml
├── LICENSE
└── _conf_schema.json
```

## 📄 License

MIT
