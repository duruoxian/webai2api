"""自定义 OpenAI 兼容站点的配置。

一个账号 = 一条记录：``base_url`` + API Key（存在 ``auth_token``）+ 模型清单
（写在 ``data/models.json``）。没有网页版那套登录态/风控，所以配置极简——
这也是「面板里填个地址就能用」能成立的原因。
"""
from __future__ import annotations

from dataclasses import dataclass


@dataclass
class OpenAICompatConfig:
    provider: str
    base_url: str
    api_key: str
    timeout: int = 120
    daily_request_limit: int = 0

    def _root(self) -> str:
        """接口根地址：容忍用户直接粘了 ``/chat/completions`` 结尾的完整地址。"""
        b = (self.base_url or "").strip().rstrip("/")
        for suffix in ("/chat/completions", "/completions"):
            if b.endswith(suffix):
                b = b[: -len(suffix)]
                break
        return b

    @property
    def chat_url(self) -> str:
        return self._root() + "/chat/completions"

    @property
    def models_url(self) -> str:
        return self._root() + "/models"

    def upstream_model(self, model: str | None) -> str:
        from ...models_config import internal_id

        m = (model or "").strip()
        return internal_id(m) if m else self.default_model

    @property
    def default_model(self) -> str:
        from ...models_config import default_model

        return default_model(self.provider)
