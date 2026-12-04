"""Structured output schemas for every AI task.

Schemas never ask the model for numeric risk scores or probabilities; those
come from deterministic code. Entity references are names copied from a
supplied list, and every factual claim must cite a supplied reference id.
"""

from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, Field

ChangeKindLit = Literal[
    "REMOVE",
    "MODIFY_INTERFACE",
    "MODIFY_BEHAVIOR",
    "REPLACE",
    "POLICY_CHANGE",
    "ORG_CHANGE",
    "UNCLEAR",
]
RelationLit = Literal[
    "DEPENDS_ON",
    "USES",
    "READS_FROM",
    "WRITES_TO",
    "INTEGRATES_WITH",
    "PROVIDES_SERVICE_TO",
    "OWNED_BY",
    "GOVERNED_BY",
    "CONSTRAINED_BY",
    "REQUIRES_APPROVAL_FROM",
]


class ChangeInterpretation(BaseModel):
    kind: ChangeKindLit = Field(
        description="The kind of change requested; UNCLEAR if it cannot be told."
    )
    targets: list[str] = Field(
        default_factory=list,
        max_length=5,
        description="Names of the entities being changed, copied exactly from the list.",
    )
    replacement: str | None = Field(
        default=None, description="For REPLACE: the name of the new thing."
    )
    ambiguities: list[str] = Field(
        default_factory=list,
        max_length=5,
        description="What is unclear and would need a human answer.",
    )


class ExtractedRelation(BaseModel):
    source: str = Field(description="Entity name copied exactly from the list.")
    relation: RelationLit
    target: str = Field(description="Entity name copied exactly from the list.")
    quote: str = Field(description="The exact words from the passage that state this relationship.")


class ExtractedRelations(BaseModel):
    relations: list[ExtractedRelation] = Field(default_factory=list, max_length=12)


class PolicyFinding(BaseModel):
    reference: str = Field(description="Id of the passage that supports the finding, e.g. P3.")
    governing_item: str = Field(
        description="Name of the policy, contract or requirement, copied from the list."
    )
    affected: list[str] = Field(
        default_factory=list, max_length=8, description="Entity names affected."
    )
    concern: str = Field(
        description="One or two sentences in your own words: how the proposed change interacts with "
        "this obligation (would breach it, needs approval under it, conflicts with another obligation). "
        "Do not just repeat the quote."
    )
    quote: str = Field(
        description="Exact words from the referenced passage stating the obligation."
    )
    kind: Literal["violation_risk", "obligation_to_check", "conflicting_obligations"]


class PolicyReview(BaseModel):
    findings: list[PolicyFinding] = Field(default_factory=list, max_length=8)
    not_assessable: list[str] = Field(
        default_factory=list, max_length=5, description="Questions the passages do not answer."
    )


class Claim(BaseModel):
    text: str = Field(description="One sentence stating a finding.")
    references: list[str] = Field(
        default_factory=list,
        max_length=6,
        description="Ids of findings (F#) or passages (P#) that support the sentence.",
    )


class Mitigation(BaseModel):
    action: str = Field(description="A concrete preventive action.")
    entities: list[str] = Field(
        default_factory=list, max_length=6, description="Entity names it concerns."
    )
    references: list[str] = Field(default_factory=list, max_length=6)


class Narrative(BaseModel):
    summary: str = Field(description="Three to five sentences for an executive reader.")
    claims: list[Claim] = Field(min_length=2, max_length=8)
    mitigations: list[Mitigation] = Field(min_length=1, max_length=6)
    open_questions: list[str] = Field(default_factory=list, max_length=5)
