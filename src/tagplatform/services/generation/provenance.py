"""候选来源是独立热梗唯一的身份依据。"""

from typing import Literal

from pydantic import BaseModel, Field, ValidationError

CandidateSource = Literal["stage1", "stage2", "character", "web_derived", "web_generic"]


class CandidateProvenance(BaseModel):
    candidate_sources: list[CandidateSource] = Field(default_factory=list)

    @property
    def is_derived_meme(self):
        return "web_derived" in self.candidate_sources

    @classmethod
    def from_storage(cls, raw: str | None):
        try:
            return cls.model_validate_json(raw or "{}")
        except ValidationError:
            return cls()


def is_derived_meme_row(row):
    return (
        row.origin == "open"
        and CandidateProvenance.from_storage(row.candidate_provenance_json).is_derived_meme
    )
