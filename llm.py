"""LLM 调用封装:担任游戏主持人与裁判。

兼容 AstrBot v3/v4 多代 provider 调用签名(ProviderRequest 对象优先,
关键字参数回退),并提供健壮的 JSON 提取,模型输出不规范时返回 None,
由各游戏自行降级到离线逻辑,保证插件在无模型商配置时依然可玩。
"""

import json
import re

from astrbot.api import logger


def extract_llm_text(resp) -> str:
    """从各版本 provider 返回值中提取纯文本。"""
    if resp is None:
        return ""
    if isinstance(resp, str):
        return resp.strip()
    for attr in ("completion_text", "result_text", "text"):
        val = getattr(resp, attr, None)
        if val:
            return str(val).strip()
    chain = getattr(resp, "result_chain", None)
    if chain:
        parts = [str(getattr(c, "text", "") or "") for c in chain]
        return "".join(parts).strip()
    return str(resp).strip()


def extract_json(text: str) -> dict | None:
    """从 LLM 输出中提取第一个 JSON 对象,容忍 markdown 代码块包裹。"""
    if not text:
        return None
    # 去掉 ```json ... ``` 围栏
    text = re.sub(r"```(?:json)?", "", text).strip()
    # 优先截取 {..} 整块(贪婪匹配最外层花括号)
    match = re.search(r"\{.*\}", text, re.DOTALL)
    if not match:
        return None
    raw = match.group(0)
    for candidate in (raw, raw.replace("'", '"')):
        try:
            data = json.loads(candidate)
            if isinstance(data, dict):
                return data
        except json.JSONDecodeError:
            continue
    return None


class LLMClient:
    """对 AstrBot 当前启用模型商的轻量封装。"""

    def __init__(self, context):
        self.context = context

    def _get_provider(self):
        try:
            return self.context.get_using_provider()
        except Exception as e:
            logger.warning(f"[ai_game_host] 获取模型商失败: {e}")
            return None

    def available(self) -> bool:
        return self._get_provider() is not None

    async def chat(self, system: str, user: str, temperature: float = 0.7) -> str | None:
        """发起一次文本对话,失败返回 None(不抛出,调用方自行降级)。

        temperature 仅为语义占位:AstrBot 的模型采样参数由面板统一配置,
        text_chat 调用不透传该参数,避免触发不同版本签名差异。
        """
        provider = self._get_provider()
        if provider is None:
            return None
        prompt = user
        resp = None
        try:
            # v4 首选: ProviderRequest 对象
            from astrbot.api.provider import ProviderRequest

            req = ProviderRequest(prompt=prompt, contexts=[], system_prompt=system)
            resp = await provider.text_chat(req)
        except ImportError:
            pass
        except TypeError:
            resp = None
        except Exception as e:
            logger.warning(f"[ai_game_host] LLM 调用失败: {e}")
            return None
        if resp is None:
            # 旧版本关键字参数逐级回退
            for kwargs in (
                {"prompt": prompt, "contexts": [], "system_prompt": system},
                {"prompt": prompt, "system_prompt": system},
                {"prompt": prompt},
            ):
                try:
                    resp = await provider.text_chat(**kwargs)
                    break
                except TypeError:
                    continue
                except Exception as e:
                    logger.warning(f"[ai_game_host] LLM 调用失败: {e}")
                    return None
        text = extract_llm_text(resp)
        return text or None

    async def chat_json(self, system: str, user: str, temperature: float = 0.7) -> dict | None:
        """发起一次要求 JSON 输出的对话,解析失败返回 None。"""
        text = await self.chat(system, user, temperature)
        if text is None:
            return None
        data = extract_json(text)
        if data is None:
            logger.debug(f"[ai_game_host] LLM 输出无法解析为 JSON: {text[:200]}")
        return data
