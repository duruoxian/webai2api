"""统一工具层：声明式 profile + 唯一编排实现。

对外只暴露三样东西：profile 怎么取（registry）、注入文本怎么来（prompts）、
一个请求的工具链路怎么走（pipeline）。
"""
from __future__ import annotations

from .pipeline import FinishResult, Prepared, ToolPipeline
from .profile import BUILTIN_PROFILES, ToolProfile, default_profile, validate_profile
from .prompts import render_tools_prompt
from .registry import all_profiles, get_profile, reload_profiles

__all__ = [
    "BUILTIN_PROFILES",
    "FinishResult",
    "Prepared",
    "ToolPipeline",
    "ToolProfile",
    "all_profiles",
    "default_profile",
    "get_profile",
    "reload_profiles",
    "render_tools_prompt",
    "validate_profile",
]
