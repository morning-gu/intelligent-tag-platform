from __future__ import annotations

from dataclasses import dataclass, field

from tagplatform.services.generation.provenance import CandidateSource
from tagplatform.services.tags.open_scoring.types import MEME_DIR_PATH, TagLevel, Target

# 影片独立衍生梗目录固定名称与路径（与通用标签库物理隔离）
ASSET_MEME_DIR_NAME = MEME_DIR_PATH
ASSET_MEME_DIR_PATH = MEME_DIR_PATH
ASSET_MEME_DIR_DESCRIPTION = (
    "从本片衍生出的标志性外号、角色称呼、出圈名台词、可套用句式或社区高热玩梗标签，"
    "仅归属本片独立使用。"
)


@dataclass(frozen=True)
class DirectoryItem:
    """开放生成可用的单个目标目录视图（content / scene）。"""

    dir_id: str  # 内部主键（绝不进入任何 LLM 提示词）
    dir_name: str  # 末级目录名
    dir_path: str  # 全局唯一全路径（如 "视觉风格/美学流派"），唯一用于提示词交互
    description: str  # 目录定义
    scope: TagLevel = "content"  # 目录适用范围（content | scene）


@dataclass(frozen=True)
class FilmReference:
    """二阶段生成使用的单部相似影片参考信息（完整保留四项来源信息）。"""

    asset_id: str  # 相似影片内部 ID（仅用于审计溯源，不进提示词）
    title: str  # ① 相似影片名
    summary: str  # ② 相似影片剧情梗概
    similarity: float  # 梗概余弦相似度（审计用）
    # ③ 标签目录（dir_id，渲染时转为 dir_path） -> ④ 参考标签名元组
    tags_by_dir: dict[str, tuple[str, ...]]


@dataclass(frozen=True)
class OpenCandidate:
    """流水线内部流转的候选标签。"""

    candidate_id: str  # 片内稳定、跨批次唯一，由程序分配
    tag: str
    desc: str
    dir_id: str | None  # [仅程序内部] 通用目录 ID；衍生梗为 None；严禁进提示词
    dir_path: str  # 通用目录全路径，或固定为 "热梗"
    dir_description: str  # 目标目录定义（用于 Judge 语义匹配评估）
    scenes: tuple[str, ...]  # 生成侧来源场景（仅用于二阶段线索与审计，严禁传给 Judge/评审）
    reason: str  # 生成理由（仅用于二阶段线索与审计，严禁传给 Judge/评审）
    source: CandidateSource  # [仅程序内部溯源] stage1 | stage2 | character | web_derived | web_generic；严禁进提示词输入或要求模型输出
    level: TagLevel  # 预期挂载层级
    target: Target  # 搜索得到的场景梗先在全片定位证据，再确定挂载点

    def __post_init__(self) -> None:
        if self.is_derived_meme:
            if self.level not in ("content", "scene"):
                raise ValueError(f"独立衍生梗 {self.candidate_id} 取证层级非法：{self.level}")
            return
        if (
            self.source == "web_generic" and self.level == "scene"
            and not self.scenes and isinstance(self.target, Target) and self.target.scope == "content"
        ):
            return
        if isinstance(self.target, Target) and self.level != self.target.scope:
            raise ValueError(
                f"目录候选 {self.candidate_id} 取证层级 {self.level} 与挂载目标层级 {self.target.scope} 不一致"
            )

    @property
    def is_derived_meme(self) -> bool:
        """是否归属影片独立“热梗”目录（直接由 source 决定，无需冗余存储字段）。"""
        return self.source == "web_derived"


@dataclass(frozen=True)
class AlignmentResult:
    band: str
    similarity: float
    tag_id: str | None = None
    name: str | None = None
    dir_id: str | None = None
    replace: bool = False


@dataclass
class PipelineAudit:
    asset_id: str
    task_id: str
    model: str
    judge_model: str
    version: str = "open-v1-rewrite"
    score_scale: tuple[int, int] = (1, 5)
    scenes: int = 0
    frames: int = 0
    params: dict = field(default_factory=dict)
    directory_paths: dict = field(default_factory=dict)
    stage1: dict = field(default_factory=dict)
    stage2: dict = field(default_factory=dict)
    character: dict = field(default_factory=dict)
    web_search: dict = field(default_factory=dict)
    candidates: list = field(default_factory=list)
    judge: dict = field(default_factory=dict)
    clustering: dict = field(default_factory=dict)
    semantic_dedup: dict = field(default_factory=dict)
    library: dict = field(default_factory=dict)
    accepted: list = field(default_factory=list)
    dropped: list = field(default_factory=list)
    usage: dict = field(default_factory=dict)
    stage: str | None = None
    skipped_reason: str | None = None
    error: str | None = None
