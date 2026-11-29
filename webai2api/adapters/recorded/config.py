"""录制式回放的配置载体：RecordingProfile + 账号行。"""
from __future__ import annotations

from dataclasses import dataclass, field


@dataclass
class RecordedConfig:
    """一个录制账号的回放配置。

    - ``profile``：accounts.profile 列里反序列化出的 ``recording`` dict
      （规格 §4 schema），**不含任何密钥明文**——凭证只以
      ``request.cred_slots`` 槽位引用 ``account`` 的列值；
    - ``account``：账号行 dict（auth_token / cookie / egress / proxy），
      仿 openai_compat 由池的 build_config 从 store 行组装并随客户端持有
      （AccountClient.account 同源，槽位解析与 egress 出口都从这取）。
    """

    provider: str
    profile: dict
    account: dict = field(default_factory=dict)
    # 网页版站生成回复普遍慢，比 openai_compat 的默认更宽
    timeout: int = 120

    @property
    def default_model(self) -> str:
        """录制时向导填的默认模型名（无则 web）；模型清单走手填不走自报。"""
        model = self.profile.get("model")
        if isinstance(model, dict):
            return str(model.get("default") or "web")
        return "web"
