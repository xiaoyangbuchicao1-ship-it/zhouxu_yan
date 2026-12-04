"""工作模式动态输出 Token 预算策略（C1）。"""

from __future__ import annotations

from backend.config.settings import Settings

WORK_MIN_OUTPUT_TOKENS = 32768


def resolve_effective_output_tokens(
    *,
    settings: Settings,
    mode: str | None,
    thinking_mode: str | None,
    model_max_output: int,
) -> int:
    """chat 模式保留紧凑默认值；work 模式自动放开至 min(模型上限, 32768)。"""
    selected_thinking = thinking_mode or settings.model.thinking_mode
    mode_cfg = settings.model.modes.get(selected_thinking) or settings.model.generation_mode
    base_tokens = int(mode_cfg.output_tokens)
    cap = max(1024, int(model_max_output))
    if mode == "work":
        target = max(base_tokens, min(cap, WORK_MIN_OUTPUT_TOKENS))
        return min(cap, target)
    return min(cap, base_tokens)
