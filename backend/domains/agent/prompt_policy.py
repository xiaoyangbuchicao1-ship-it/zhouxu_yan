"""工具权限 + 运行模式 + 技能说明单一真相源系统提示词生成器。"""

from __future__ import annotations

from datetime import datetime, timezone

from backend.config.settings import Settings
from backend.contracts.modules.loop import ToolSpec

_CHAT_READONLY_TOOL_DESCRIPTIONS = {
    "dynamic_rag_search": "动态法规检索",
    "search_cases": "海事案例检索",
    "read_case": "海事案例原文读取",
    "information_card_search": "论文信息卡检索",
    "information_card_read": "论文信息卡读取",
    "capability_card_select": "科研能力卡检索",
    "capability_card_read": "科研能力卡读取",
    "web_search": "联网检索",
    "web_read": "网页正文读取",
    "read_material": "用户材料读取",
    "search_material": "用户材料搜索",
    "read_skill": "只读/工作技能读取",
}


def build_system_prompt(
    settings: Settings,
    *,
    mode: str | None,
    tools: list[ToolSpec],
    purpose: str = "main",
    active_skills: list[dict] | None = None,
    has_staged_inputs: bool = False,
    protocol: str | None = None,
) -> str:
    """根据当前实际模式与锁定工具表生成唯一一致的系统提示词（无内部冲突指令）。"""
    if purpose == "compaction":
        from backend.adapters.llm.compaction import COMPACT_PROMPT

        return COMPACT_PROMPT + "\n" + settings.prompts.get("compaction", "")

    prompts = settings.prompts
    sections = [
        prompts.get("system", "").strip(),
        prompts.get("task", "").strip(),
        prompts.get("evidence", "").strip(),
        prompts.get("delivery", "").strip(),
    ]
    tool_names = {t.name for t in tools}

    if mode == "work":
        sections.append(
            "当前运行处于【工作模式（work）】：已完整开放工作区读写、沙箱执行与论文双端编译（PDF/Word）。"
            + (
                "绑定材料原件及解析全文已挂载至只读目录 `inputs/*.md`，应优先使用 `read` 读取全文提取已有题目、作者、基金与引注，禁止修改 `inputs/` 或用 `read_material` 重复重读，也禁止向用户追问原稿已有字段。"
                if has_staged_inputs
                else ""
            )
            + "在写作/编译前应按技能规范完成法规、案例与文献建证，全部完成撰写并编译校验后再面向用户输出交付结论。"
            + (
                "本协议单轮仅执行 1 次工具调用：请先完成充分的法规、案例与文献检索（建议覆盖三库与关键核验）再动笔；撰稿与批量清理多处措辞/格式时，优先用单次脚本（bash/python）一次性完成全稿替换与自检，再单次编译，避免拆成十几轮逐句 edit。"
                if protocol == "openai_responses"
                else ""
            )
        )
    else:
        available_labels = [
            label for name, label in _CHAT_READONLY_TOOL_DESCRIPTIONS.items() if name in tool_names
        ]
        summary = "、".join(available_labels) if available_labels else "只读知识检索与技能读取"
        sections.append(
            f"当前运行处于【聊天模式（chat）】：以下只读研究工具与只读技能均已直接开放，可直接调用（{summary}），无需为此申请升级工作模式。"
            + (
                "仅当用户明确要求写入/修改文件、执行脚本或编译生成 PDF/Word 文档时，才调用 `request_work_mode`；若只是普通法规问答、案例检索、文献研判或文本起草，严禁弹出升级工作模式确认。"
                if "request_work_mode" in tool_names
                else ""
            )
        )

    sections.append(
        "原生交互与交付纪律：直接调用所需业务工具或直接以纯净 Markdown 正文回复最终成果（不要输出思考/规划套话、内部工具名、编号或路径）；"
        + f"仅当缺少会彻底改变结论的关键私有事实且无法通过工具获取时，才调用 `{settings.model.clarification_tool}` 一次打包 1~3 个必要问题向用户确认。"
    )

    if active_skills:
        skill_list = "、".join(str(s.get("skill_id")) for s in active_skills if s.get("skill_id"))
        if skill_list:
            sections.append(f"当前已激活技能：{skill_list}；被更高完整技能替代（superseded）的只读研究技能禁止再重读。")

    if purpose == "finalization":
        final_prompt = prompts.get("finalization", "").strip()
        if final_prompt:
            sections.append(final_prompt)

    date_prompt = prompts.get("runtime_date", "").format(
        current_date=datetime.now(timezone.utc).date().isoformat()
    ).strip()
    if date_prompt:
        sections.append(date_prompt)

    return "\n\n".join(part for part in sections if part)
