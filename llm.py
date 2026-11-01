"""LLM 调用封装:担任游戏主持人与裁判。

按当前 AstrBot 版本优先使用 text_chat(prompt=..., contexts=..., system_prompt=...);
仅当旧版签名缺少 prompt 参数时才回退到 ProviderRequest 对象。
统一处理超时、重试与结果缓存,调用失败返回 None,
由各游戏自行降级到离线逻辑,保证插件在无模型商配置时依然可玩。
"""

import asyncio
import inspect
import json
import re
from collections import OrderedDict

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

    def __init__(self, context, config=None):
        self.context = context
        self.config = config or {}
        self.last_error: str | None = None
        self._cache: OrderedDict[tuple[str, str, str], str] = OrderedDict()
        self._cache_limit = 128

    def _cfg(self, key: str, default):
        try:
            return self.config.get(key, default)
        except Exception:
            return default

    def clear_error(self):
        self.last_error = None

    async def _get_provider(self, umo: str | None = None):
        """优先走异步接口(AstrBot 4.2x+),旧版回退到同步接口。"""
        getter = getattr(self.context, "get_using_provider_async", None)
        if getter is not None:
            try:
                return await getter(umo)
            except TypeError:
                try:
                    return await getter()
                except Exception as e:
                    logger.warning(f"[ai_game_host] 获取模型商失败: {e}")
                    return None
            except Exception as e:
                logger.warning(f"[ai_game_host] 获取模型商失败: {e}")
                return None
        try:
            return self.context.get_using_provider(umo)
        except TypeError:
            try:
                return self.context.get_using_provider()
            except Exception as e:
                logger.warning(f"[ai_game_host] 获取模型商失败: {e}")
                return None
        except Exception as e:
            logger.warning(f"[ai_game_host] 获取模型商失败: {e}")
            return None

    async def available(self, umo: str | None = None) -> bool:
        provider = await self._get_provider(umo)
        if provider is None:
            self.last_error = "未配置可用模型商"
            return False
        return True

    # ---- 结果缓存 ----

    def _cache_get(self, key: tuple[str, str, str]) -> str | None:
        value = self._cache.get(key)
        if value is None:
            return None
        self._cache.move_to_end(key)
        return value

    def _cache_put(self, key: tuple[str, str, str], value: str):
        self._cache[key] = value
        self._cache.move_to_end(key)
        while len(self._cache) > self._cache_limit:
            self._cache.popitem(last=False)

    def _styled_system(self, system: str) -> str:
        style = str(self._cfg("host_style", "") or "").strip()
        if not style:
            return system
        return (
            f"{system}\n风格要求:在 JSON 的回复、理由等文本字段中体现"
            f"“{style}”的语气,但仍只输出 JSON。"
        )

    # ---- 调用 ----

    async def chat(self, umo: str | None, system: str, user: str,
                   temperature: float = 0.7) -> str | None:
        """发起一次文本对话,失败返回 None(不抛出,调用方自行降级)。

        temperature 仅为语义占位:AstrBot 的模型采样参数由面板统一配置,
        text_chat 调用不透传该参数,避免触发不同版本签名差异。
        """
        key = (umo or "", system, user)
        cached = self._cache_get(key)
        if cached is not None:
            return cached

        provider = await self._get_provider(umo)
        if provider is None:
            self.last_error = "未配置可用模型商"
            return None

        try:
            timeout = float(self._cfg("llm_timeout_seconds", 15) or 15)
        except (TypeError, ValueError):
            timeout = 15.0
        timeout = max(1.0, timeout)
        try:
            retries = int(self._cfg("llm_max_retries", 1) or 0)
        except (TypeError, ValueError):
            retries = 0
        retries = max(0, retries)

        error = ""
        for _ in range(retries + 1):
            try:
                resp = await asyncio.wait_for(
                    self._call(provider, system, user), timeout=timeout
                )
            except asyncio.TimeoutError:
                error = f"调用超时({timeout:g}s)"
                logger.warning(f"[ai_game_host] LLM {error}")
                continue
            except Exception as e:
                error = str(e) or e.__class__.__name__
                logger.warning(f"[ai_game_host] LLM 调用失败: {error}")
                continue

            text = extract_llm_text(resp)
            if text:
                self.last_error = None
                self._cache_put(key, text)
                return text
            error = "模型返回为空"
            logger.debug("[ai_game_host] LLM 返回空文本")

        self.last_error = error or "调用失败"
        return None

    async def _call(self, provider, system: str, user: str):
        """按 provider 的实际签名选择调用方式。"""
        system_prompt = self._styled_system(system)
        try:
            params = inspect.signature(provider.text_chat).parameters
        except (TypeError, ValueError):
            params = {}

        if "prompt" in params or not params:
            try:
                return await provider.text_chat(
                    prompt=user, contexts=[], system_prompt=system_prompt
                )
            except TypeError:
                # 少数旧版签名虽然带 prompt，但内部不接受这些关键字
                pass

        try:
            from astrbot.api.provider import ProviderRequest

            req = ProviderRequest(
                prompt=user, contexts=[], system_prompt=system_prompt
            )
            return await provider.text_chat(req)
        except TypeError:
            # 极老版本:只接受 prompt
            return await provider.text_chat(user)

    async def chat_json(self, umo: str | None, system: str, user: str,
                        temperature: float = 0.7) -> dict | None:
        """发起一次要求 JSON 输出的对话,解析失败返回 None。"""
        text = await self.chat(umo, system, user, temperature)
        if text is None:
            return None
        data = extract_json(text)
        if data is None:
            # 无效 JSON 不留在缓存里,否则同一请求会永远失败
            self._cache.pop((umo or "", system, user), None)
            self.last_error = "模型输出不是有效 JSON"
            logger.debug(f"[ai_game_host] LLM 输出无法解析为 JSON: {text[:200]}")
        return data
