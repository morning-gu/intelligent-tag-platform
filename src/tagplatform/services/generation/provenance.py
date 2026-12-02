"""开放标签候选来源及可追溯网页证据。"""
from typing import Literal

from pydantic import BaseModel, Field, ValidationError

from tagplatform.services.generation.movie_memes import Candidate

CandidateSource = Literal["scene", "film", "web"]


class CandidateProvenance(BaseModel):
    candidate_sources: list[CandidateSource] = Field(default_factory=list, exclude_if=lambda value: not value)
    web_memes: list[Candidate] = Field(default_factory=list, exclude_if=lambda value: not value)

    @classmethod
    def from_storage(cls, raw: str | None) -> "CandidateProvenance":
        if raw:
            try:
                return cls.model_validate_json(raw)
            except ValidationError:
                pass
        return cls()
