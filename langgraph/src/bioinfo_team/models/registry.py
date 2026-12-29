"""模型槽位解析：provider/model/base_url/key 从哪来、缺了怎么报。

解析优先级（同一项按先后）：CLI 参数 > 环境变量 > `config/models.toml` > 密钥文件。
`config/models.toml` 允许缺失（gitignored），但**缺了就必须能说清缺哪一项**。

四个槽位（supervisor / executor / audit-step / audit-final）目前用同一份配置；
P1 只真正调用 supervisor 与 executor 两个。
"""

from __future__ import annotations

import os
import stat
import tomllib
from dataclasses import dataclass
from pathlib import Path

from .base import ModelConfigError
from .mock import MockModel, load_script
from .openai_compat import OpenAICompatModel, SlotConfig

SLOTS = ("supervisor", "executor", "audit-step", "audit-final")
MOCK_PROVIDER = "mock"
CONFIG_PATH = Path(__file__).resolve().parent.parent / "config" / "models.toml"
SECRETS_PATH = Path.home() / ".config" / "bioinfo-team" / "secrets.toml"

ENV_PROVIDER = "BIOINFO_TEAM_PROVIDER"
ENV_API_KEY = "BIOINFO_TEAM_API_KEY"
ENV_BASE_URL = "BIOINFO_TEAM_BASE_URL"
ENV_SCRIPT = "BIOINFO_TEAM_MOCK_SCRIPT"
ENV_FAKE_NOW = "BIOINFO_TEAM_FAKE_NOW"
# 让测试/多机可以指向别的配置文件（不设则用包内与 ~/.config）
ENV_MODELS_CONFIG = "BIOINFO_TEAM_MODELS_CONFIG"
ENV_SECRETS_FILE = "BIOINFO_TEAM_SECRETS_FILE"


@dataclass
class ResolvedModel:
    provider: str
    model: str
    script_path: Path | None
    fake_now: str

    def build(self):
        if self.provider == MOCK_PROVIDER:
            if self.script_path is None:
                raise ModelConfigError(
                    "mock 模式必须指定剧本：用 --script <路径> 或 BIOINFO_TEAM_MOCK_SCRIPT"
                )
            return MockModel(load_script(self.script_path), self.fake_now)
        # 非 mock：一律走 openai 兼容适配器，缺 model/key/base_url 直接抛 ModelConfigError
        slot_config = resolve_slot("supervisor", provider=self.provider)
        return OpenAICompatModel(slot_config)


def load_models_config(path: Path | None = None) -> dict:
    if path is not None:
        target = Path(path)
    else:
        target = Path(os.environ.get(ENV_MODELS_CONFIG) or CONFIG_PATH)
    if not target.is_file():
        return {}
    try:
        return tomllib.loads(target.read_text(encoding="utf-8"))
    except (OSError, UnicodeDecodeError, tomllib.TOMLDecodeError) as exc:
        raise ModelConfigError(f"模型配置无法解析：{target}：{exc}") from exc


def _read_secrets(path: Path | None) -> dict:
    target = Path(path).expanduser() if path is not None else Path(
        os.environ.get(ENV_SECRETS_FILE) or SECRETS_PATH
    ).expanduser()
    if not target.is_file():
        return {}
    mode = stat.S_IMODE(target.stat().st_mode)
    if mode != 0o600:
        raise ModelConfigError(f"密钥文件权限必须是 600，当前 {oct(mode)}：{target}（chmod 600 {target}）")
    try:
        return tomllib.loads(target.read_text(encoding="utf-8"))
    except (OSError, UnicodeDecodeError, tomllib.TOMLDecodeError) as exc:
        raise ModelConfigError(f"密钥文件无法解析：{target}：{exc}") from exc


def resolve_slot(
    slot: str,
    *,
    provider: str | None,
    config: dict | None = None,
    secrets_path: Path | None = None,
    env: dict[str, str] | None = None,
) -> SlotConfig:
    """解析单个槽位；缺项不报错，交给 `openai_compat.validate` 统一报（信息更全）。"""
    environ = env if env is not None else os.environ
    data = config if config is not None else load_models_config()
    slot_data = (data.get("slots") or {}).get(slot, {}) or {}
    defaults = data.get("defaults") or {}

    resolved_provider = provider or environ.get(ENV_PROVIDER) or defaults.get("provider", "")
    base_url = slot_data.get("base_url") or environ.get(ENV_BASE_URL, "")
    key_env = slot_data.get("key_env", ENV_API_KEY)
    api_key = environ.get(key_env, "")
    if not api_key:
        secrets = _read_secrets(secrets_path)
        api_key = ((secrets.get("slots") or {}).get(slot, {}) or {}).get("api_key", "") or secrets.get("api_key", "")

    return SlotConfig(
        slot=slot,
        provider=str(resolved_provider or ""),
        model=str(slot_data.get("model", "") or ""),
        base_url=str(base_url or ""),
        api_key=str(api_key or ""),
    )


def resolve_model(
    provider: str | None,
    *,
    script_path: str | None = None,
    config_path: Path | None = None,
    env: dict[str, str] | None = None,
) -> ResolvedModel:
    """解析本次运行的 provider 与（mock 时的）剧本。"""
    environ = env if env is not None else os.environ
    data = load_models_config(config_path)
    resolved_provider = provider or environ.get(ENV_PROVIDER) or (data.get("defaults") or {}).get("provider", "")
    if not resolved_provider:
        raise ModelConfigError(
            "没指定 provider。三处可填：\n"
            "  1) CLI 参数 --provider mock|openai_compat\n"
            f"  2) 环境变量 {ENV_PROVIDER}\n"
            "  3) config/models.toml 的 [defaults].provider"
        )
    raw_script = script_path or environ.get(ENV_SCRIPT)
    fake_now = environ.get(ENV_FAKE_NOW, "")
    return ResolvedModel(
        provider=str(resolved_provider),
        model=str(((data.get("slots") or {}).get("supervisor", {}) or {}).get("model", "")),
        script_path=Path(raw_script).expanduser() if raw_script else None,
        fake_now=fake_now,
    )


def model_map(provider: str, config: dict | None = None) -> dict[str, str]:
    """provenance 里记录的"槽位 → provider:model"（不含 key）。"""
    data = config if config is not None else load_models_config()
    slots = data.get("slots") or {}
    return {
        slot: f"{provider}:{(slots.get(slot) or {}).get('model', 'script')}"
        for slot in SLOTS
    }
