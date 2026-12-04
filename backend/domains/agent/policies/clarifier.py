"""单卡批量追问契约与输入载荷构造（C3）。"""

from __future__ import annotations

from pydantic import Field

from backend.contracts.harness.lifecycle import ClarificationItem, InputOption, InputRequest
from backend.contracts.schemas.core import Contract


class ClarificationBatch(Contract):
    """一次追问展示在一张前端卡片上的多问题清单。"""

    questions: list[ClarificationItem] = Field(min_length=1)


def build_clarification_payload(items: list[ClarificationItem | str]) -> ClarificationBatch:
    normalized: list[ClarificationItem] = []
    for idx, item in enumerate(items, start=1):
        if isinstance(item, ClarificationItem):
            normalized.append(item)
        else:
            text = str(item).strip()
            if text:
                normalized.append(ClarificationItem(key=f"q{idx}", prompt=text))
    if not normalized:
        normalized.append(ClarificationItem(key="q1", prompt="请补充继续执行所需的必要信息。"))
    return ClarificationBatch(questions=normalized)


def build_input_request(
    *,
    session_id: str,
    run_id: str,
    raw_questions: list[str],
    kind: str = "clarification",
    options: list[dict] | None = None,
    allow_free_text: bool = True,
) -> InputRequest:
    clean = [str(q).strip() for q in raw_questions if str(q).strip()][:5]
    batch = build_clarification_payload(clean)
    joined_question = clean[0] if len(clean) == 1 else "请一次性补充以下信息：\n" + "\n".join(
        f"{idx}. {q}" for idx, q in enumerate(clean, start=1)
    )
    opt_objs = [InputOption.model_validate(o) for o in (options or [])]
    return InputRequest(
        session_id=session_id,
        run_id=run_id,
        kind=kind,  # type: ignore[arg-type]
        question=joined_question,
        options=opt_objs,
        questions=batch.questions,
        allow_free_text=allow_free_text,
    )
