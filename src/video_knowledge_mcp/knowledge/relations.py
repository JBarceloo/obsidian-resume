"""Controlled relation vocabulary and validation of agent-proposed relations."""

from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, Field, field_validator

RelationType = Literal[
    "extends",
    "supports",
    "contradicts",
    "explains",
    "applies_to",
    "example_of",
    "prerequisite_for",
    "related_to",
    "compares_with",
]

RELATION_TYPES: dict[str, str] = {
    "extends": "the new document expands an existing idea",
    "supports": "it brings arguments or evidence for an idea",
    "contradicts": "it makes a claim incompatible with another one (claims and evidence required)",
    "explains": "it explains a concept in more depth",
    "applies_to": "it applies a concept to a practical case",
    "example_of": "it is an example of a general concept",
    "prerequisite_for": "one concept is needed to understand the other",
    "related_to": "thematic relation with no more specific type",
    "compares_with": "it compares two methods, theories or approaches",
}

# Short Spanish labels used inside notes (the vault is written in Spanish).
RELATION_LABELS_ES: dict[str, str] = {
    "extends": "amplía",
    "supports": "respalda",
    "contradicts": "contradice",
    "explains": "explica",
    "applies_to": "aplica",
    "example_of": "ejemplifica",
    "prerequisite_for": "es prerrequisito de",
    "related_to": "se relaciona con",
    "compares_with": "compara con",
}

ContradictionKind = Literal["real", "temporal_change", "terminology", "opinion"]


class RelationInput(BaseModel):
    target: str = Field(
        description="Existing note: vault-relative path (preferred) or exact note title.",
        min_length=1,
        max_length=300,
    )
    type: RelationType
    justification: str = Field(
        description="Why the relation holds, in one or two sentences (Spanish). Shared keywords "
        "are not a justification.",
        min_length=20,
        max_length=600,
    )
    evidence: str = Field(
        description="Concrete support from the video: timestamp and/or short paraphrase or quote.",
        min_length=5,
        max_length=600,
    )
    confidence: float = Field(ge=0, le=1, description="Agent confidence in the relation, 0-1.")
    target_claim: str | None = Field(
        default=None,
        max_length=600,
        description="Required for 'contradicts': what the existing note claims.",
    )
    source_claim: str | None = Field(
        default=None,
        max_length=600,
        description="Required for 'contradicts': what the video claims.",
    )
    contradiction_kind: ContradictionKind | None = Field(
        default=None,
        description="For 'contradicts': real contradiction, temporal change, terminology "
        "difference or difference of opinion.",
    )

    @field_validator("target")
    @classmethod
    def _strip_link(cls, value: str) -> str:
        value = value.strip()
        if value.startswith("[[") and value.endswith("]]"):
            value = value[2:-2].split("|")[0]
        return value.strip()

    def problems(self) -> list[str]:
        issues: list[str] = []
        if self.type == "contradicts":
            if not self.target_claim or not self.source_claim:
                issues.append("'contradicts' needs target_claim and source_claim")
            if not self.contradiction_kind:
                issues.append("'contradicts' needs contradiction_kind")
        words = {w for w in self.justification.lower().split() if len(w) > 3}
        if len(words) < 4:
            issues.append("justification is too thin to be semantic")
        return issues


class ResolvedRelation(BaseModel):
    target_path: str
    target_link: str
    type: RelationType
    justification: str
    evidence: str
    confidence: float
    target_claim: str | None = None
    source_claim: str | None = None
    contradiction_kind: ContradictionKind | None = None


class RejectedRelation(BaseModel):
    target: str
    type: str
    reason: str


def _one_line(text: str | None) -> str:
    """Agent text rendered inside a list item: one line, no link or comment syntax."""
    flat = " ".join((text or "").split())
    return flat.replace("[[", "\\[\\[").replace("]]", "\\]\\]").replace("%%", "\\%\\%")


def render_relation_line(relation: ResolvedRelation) -> str:
    """Line for the article's '## Relaciones con mi conocimiento' section."""
    line = f"- {relation.target_link} — `{relation.type}`: {_one_line(relation.justification)}"
    if relation.type == "contradicts":
        line += (
            f" Afirmación de la nota: «{_one_line(relation.target_claim)}». "
            f"Afirmación del vídeo: «{_one_line(relation.source_claim)}». "
            f"Tipo de discrepancia: {relation.contradiction_kind}."
        )
    line += f" Evidencia: {_one_line(relation.evidence)}"
    return line


def render_backlink_line(article_link: str, relation: ResolvedRelation) -> str:
    """Line appended to an existing note's managed section."""
    return f"- {article_link} — `{relation.type}`: {_one_line(relation.justification)}"
