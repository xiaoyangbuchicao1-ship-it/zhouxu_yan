"""Contracts for research information cards and method cards.

Information cards are evidence candidates. Capability cards are method
resources. Keeping the contracts separate prevents a paper author's claim from
being treated as a current legal rule or a method instruction from becoming
evidence.
"""

from __future__ import annotations

from pydantic import Field

from backend.contracts.schemas.core import Contract


class InformationCardSearchInput(Contract):
    query: str = Field(min_length=2, max_length=500)
    limit: int = Field(default=6, ge=1, le=20)
    evidence_type: str | None = Field(default=None, min_length=1, max_length=80, description="唯一有效值为 paper_excerpt（论文摘录）；不确定时省略。")
    topics: list[str] = Field(default_factory=list, max_length=8, description="仅使用 8 个固定英文枚举：shipping_trade、ship_seafarer、liability_compensation、contract_cargo、jurisdiction_arbitration、safety_emergency、maritime_law_general、pollution_environment；不确定时省略，不要自造或翻译标签。")


class InformationCardReadInput(Contract):
    card_id: str = Field(min_length=1, max_length=160)


class CapabilityCardSelectInput(Contract):
    query: str = Field(min_length=2, max_length=500)
    limit: int = Field(default=3, ge=1, le=8)


class CapabilityCardReadInput(Contract):
    candidate_id: str = Field(min_length=1, max_length=160)
