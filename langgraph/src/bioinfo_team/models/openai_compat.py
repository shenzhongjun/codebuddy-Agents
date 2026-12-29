"""真模型适配器（openai 兼容端点）——P1 只做配置校验，不写请求逻辑。

为什么 P1 故意不实现 `chat()`：
P1 的验收全是 mock 跑出来的；把"发请求"提前写进来，会让 B1–B9 的确定性验收混入外部变量。
所以这里只做三件事：读配置、校验必填、显式抛 NotImplementedError。请求逻辑（标准库 urllib）
在 P1.5 单独实现、单独提交。

铁律 6：provider/model/base_url/key 任一缺失都抛 `ModelConfigError`（退出码 2），
不允许悄悄回落到 mock。
"""

from __future__ import annotations

import os
from dataclasses import dataclass

from .base import ChatModel, ChatRequest, ChatResponse, ModelConfigError

REQUIRED_FIELDS = ("provider", "model", "base_url", "api_key")


@dataclass
class SlotConfig:
    slot: str
    provider: str = ""
    model: str = ""
    base_url: str = ""
    api_key: str = ""  # 只在内存里用；不许进 state / 日志 / 报告

    def missing(self) -> list[str]:
        return [name for name in REQUIRED_FIELDS if not getattr(self, name)]

    def describe(self) -> str:
        """脱敏描述，可安全打印。"""
        key = "***" if self.api_key else "（空）"
        return f"slot={self.slot} provider={self.provider} model={self.model} base_url={self.base_url} key={key}"


def validate(slot_config: SlotConfig, *, hint: str = "") -> None:
    missing = slot_config.missing()
    if not missing:
        return
    message = (
        f"模型槽位 {slot_config.slot} 缺必填项 {missing}。三处可填：\n"
        f"  1) config/models.toml 的 [slots.{slot_config.slot}]（provider/model/base_url）\n"
        f"  2) 环境变量 BIOINFO_TEAM_PROVIDER / BIOINFO_TEAM_BASE_URL / BIOINFO_TEAM_API_KEY\n"
        f"  3) ~/.config/bioinfo-team/secrets.toml（600）里的 api_key"
    )
    if hint:
        message += f"\n  提示：{hint}"
    raise ModelConfigError(message)


class OpenAICompatModel(ChatModel):
    provider = "openai_compat"

    def __init__(self, slot_config: SlotConfig) -> None:
        validate(slot_config)
        self.config = slot_config
        self.model = slot_config.model

    def chat(self, request: ChatRequest) -> ChatResponse:  # pragma: no cover - P1 不走这里
        raise NotImplementedError(
            "P1 只交付 mock 闭环：真模型请求逻辑在 P1.5 实现（标准库 urllib，按完整 /chat/completions 端点用）"
        )
