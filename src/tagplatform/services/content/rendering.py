"""选中模态的可见材料。场景头提供引用标识，自身不构成证据。"""

from dataclasses import dataclass, field
from typing import Literal

from tagplatform.schemas import ContentJSON
from tagplatform.schemas.content import Character, Scene
from tagplatform.services.content.characters import (
    CharacterIndex,
    CharacterProfile,
    build_character_index,
)
from tagplatform.services.content.materials import (
    character_material,
    scene_block,
    stage1_chunk_material,
    stage2_material,
)

ALL_MODALITIES = frozenset(("script", "dialogue", "video"))


def _frame_scene_id(part) -> str | None:
    if isinstance(part, dict) and part.get("type") == "text":
        text = part.get("text", "")
        if text.startswith("〔关键帧〕"):
            return text.removeprefix("〔关键帧〕").rsplit(" 第 ", 1)[0]
    return None


def _filter_frame_parts(parts, allowed):
    filtered = []
    keep = False
    for part in parts:
        sid = _frame_scene_id(part)
        if sid is not None:
            keep = sid in allowed
        if keep:
            filtered.append(part)
    return tuple(filtered)


@dataclass(frozen=True)
class CharacterMaterial:
    material: "FilmMaterial"
    characters: tuple[CharacterProfile, ...]
    name_by_id: dict[str, str]
    id_by_name: dict[str, str]
    scene_ids: tuple[str, ...]


@dataclass(frozen=True)
class FilmMaterial:
    """选择/过滤结构：场景文本按消费方字段集即时渲染（spec §12.1 拍板 1）。

    scope="content" 全片（`.text` = stage2_material）；scope="scene" 场景
    子集（`.text` = stage1_chunk_material，`_selected` 为影片表序选中的
    scene_id，`()` 表示全量）；scope="character" 角色级（仅
    CharacterMaterial.material 使用，`.text` = character_material，
    `_character` 为原始角色行）。`known_ids` 名称冻结（open_scoring/
    recovery.py 消费）：证据可见集 = 被关键帧覆盖或场景块多于 scene_id
    一行（等价旧「in framed or '\\n' in rendered」语义）。
    """

    content: ContentJSON
    modalities: frozenset[str] | None
    parts: tuple
    known_ids: frozenset[str]
    scope: Literal["content", "scene", "character"] = "content"
    _selected: tuple[str, ...] = field(default=(), repr=False, compare=False)
    _character: Character | None = field(default=None, repr=False, compare=False)
    _characters: CharacterIndex | None = field(default=None, repr=False, compare=False)

    @property
    def characters(self) -> CharacterIndex:
        if self._characters is None:
            object.__setattr__(
                self, "_characters", build_character_index(self.content, self.known_ids)
            )
        return self._characters

    @property
    def _scenes(self) -> tuple[Scene, ...]:
        """当前 scope 携带的场景对象（影片表序）：`_selected` 为空表示全量
        表序，否则按选中 scene_id 切片（scene 子集 / 角色出场场景）。"""
        scenes = self.content.content.scenes
        if not self._selected:
            return tuple(scenes)
        by_id = {scene.scene_id: scene for scene in scenes}
        return tuple(by_id[sid] for sid in self._selected if sid in by_id)

    @property
    def text(self) -> str:
        if self.scope == "scene":
            return stage1_chunk_material(self.content, self._scenes, self.modalities)
        if self.scope == "character":
            return character_material(self.content, self._character, self.modalities)
        return stage2_material(self.content, self.modalities)

    @property
    def scene_texts(self) -> tuple[tuple[str, str], ...]:
        """(scene_id, 场景块文本) 序（recovery scene_order/取证解包兼容），
        块按 scene_block(audio=True) 即时渲染。"""
        return tuple(
            (scene.scene_id, scene_block(scene, self.modalities, audio=True))
            for scene in self._scenes
        )

    @classmethod
    def build(cls, content, modalities, frames=()):
        active = ALL_MODALITIES if modalities is None else set(modalities)
        parts = tuple(frames or ()) if "video" in active else ()
        framed = {sid for p in parts if (sid := _frame_scene_id(p))}
        visible = set()
        for scene in content.content.scenes:
            # 可见性按 audio=True 块判定：audio-event-only 场景（仅音频事件
            # 无其他字段）因此可见；content scope（stage2 audio=False）引用
            # 它时块只剩 scene_id 一行——LLM 看不到支持行（T6 评审留观）。
            rendered = scene_block(scene, active, audio=True)
            if scene.scene_id in framed or "\n" in rendered:
                visible.add(scene.scene_id)
        return cls(content, modalities, parts, frozenset(visible))

    def for_scenes(self, scene_ids) -> "FilmMaterial":
        # 留观：scope="character" 的材料经本方法派生会静默丢 _character 状态
        # （派生结果按 scene 口径渲染，现无调用方触达）——角色级场景子集须走 for_character。
        allowed = frozenset(filter(None, scene_ids))
        base = self._selected or tuple(scene.scene_id for scene in self.content.content.scenes)
        return FilmMaterial(
            self.content,
            self.modalities,
            _filter_frame_parts(self.parts, allowed),
            self.known_ids & allowed,
            "scene",
            tuple(sid for sid in base if sid in allowed),
            _characters=self._characters,
        )

    def for_character(self, character_id: str) -> CharacterMaterial:
        """单角色材料（spec §12.1 拍板 8：多角色 union 形态不存在）。"""
        index = self.characters
        profile = index.by_id.get(character_id)
        if profile is None:
            raise ValueError(f"无效或不合格的目标角色：{character_id}")
        allowed = frozenset(profile.visible_scene_ids)
        sub_material = FilmMaterial(
            self.content,
            self.modalities,
            _filter_frame_parts(self.parts, allowed),
            self.known_ids & allowed,
            "character",
            profile.visible_scene_ids,
            _character=index.raw_by_id[character_id],
            _characters=index,
        )
        return CharacterMaterial(
            material=sub_material,
            characters=(profile,),
            name_by_id={profile.character_id: profile.name},
            id_by_name={profile.name: profile.character_id},
            scene_ids=profile.visible_scene_ids,
        )


def messages(system, body):
    return [dict(role="system", content=system), dict(role="user", content=body)]
