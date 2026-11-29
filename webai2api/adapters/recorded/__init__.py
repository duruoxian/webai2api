"""录制式网页版站点回放三件套（config / client / pool）。

RecordingProfile（accounts.profile 列的 ``recording`` 键，规格 §4）描述一次
录制的请求模板与响应解析方式；本包按它做纯 HTTP 重放，再经
``GenericPseudoClient`` 包成标准池客户端（工具调用走统一工具层伪桥接）。

接线：``providers._ensure_pool`` 按 profile 分派进入（Task 4）；面板向导
（Task 5/6）负责从 HAR 生成 profile 并写入账号行。凭证永不明文进
profile——只以 ``cred_slots`` 槽位引用账号列（auth_token / cookie）。
"""
from .config import RecordedConfig
from .client import (
    RecordedError,
    RecordedPseudoClient,
    RecordedTransport,
    validate_profile,
)
from .pool import RecordedPool, build_recorded_pool

__all__ = [
    "RecordedConfig",
    "RecordedError",
    "RecordedPseudoClient",
    "RecordedTransport",
    "RecordedPool",
    "build_recorded_pool",
    "validate_profile",
]
