from dataclasses import dataclass
from typing import Literal

TagLevel = Literal["content", "scene", "character"]
MEME_DIR_PATH = "热梗"
VALID_TARGET_SCOPES = frozenset({"content", "scene", "character"})


@dataclass(frozen=True)
class Target:
    scope: TagLevel
    id: str

    def __post_init__(self):
        if self.scope not in VALID_TARGET_SCOPES:
            raise ValueError(f"不支持的目标范围：{self.scope}")
        if not isinstance(self.id, str) or not self.id.strip():
            raise ValueError(f"目标缺少有效 ID：{self.scope}")


@dataclass(frozen=True)
class JudgeVerdict:
    """单条标签的 1–5 分制评分结果（Judge 与独立评审共用结构）。"""

    candidate_id: str  # 由请求上下文回填，不要求模型输出
    tag: str
    relevance: int | None  # 1–5 或 None（无法判断）
    relevance_reason: str
    semantics: int | None  # 1–5 或 None（无法判断）
    semantics_reason: str
    value_scores: dict[str, int]  # 热梗仅含 presentation 和 search
    value_reasons: dict[str, str]
    value: float | None  # 按质量口径加权聚合后的 1.00–5.00 分
    evidence_scene_ids: tuple[str, ...]  # 结构化引用与理由正则提取结果合并后的有效场景
    confidence: float  # [0.0, 1.0]
    score_pass: bool | None  # True=过线 / False=未过线 / None=无法判断
    score_reason: str  # 程序判定原因


@dataclass(frozen=True)
class ScoringItem:
    candidate_id: str
    tag: str
    desc: str | None
    level: TagLevel
    dir_path: str | None
    dir_description: str | None
    target: Target

    @property
    def quality_scope(self):
        return "meme" if self.dir_path == MEME_DIR_PATH else self.level
