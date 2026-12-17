"""角色筛选与出场材料索引，供角色级生成、生产 Judge 与独立评审共用。"""

from __future__ import annotations

from collections import Counter
from collections.abc import Iterable, Sequence
from dataclasses import dataclass

from tagplatform.schemas import ContentJSON
from tagplatform.schemas.content import Character


def _clean(value: str | None) -> str:
    return value.strip() if isinstance(value, str) else ""


def eligible_character(character: Character) -> bool:
    return bool(_clean(character.name) and _clean(character.description))


@dataclass(frozen=True)
class CharacterProfile:
    character_id: str
    name: str
    description: str
    order: int
    scene_ids: tuple[str, ...]
    visible_scene_ids: tuple[str, ...]


@dataclass(frozen=True)
class SkippedCharacter:
    character_id: str
    name: str
    reason: str
    scene_count: int = 0


@dataclass(frozen=True)
class CharacterIndex:
    total_count: int
    eligible: tuple[CharacterProfile, ...]
    usable: tuple[CharacterProfile, ...]
    no_material: tuple[CharacterProfile, ...]
    by_id: dict[str, CharacterProfile]
    raw_by_id: dict[str, Character]
    duplicate_ids: frozenset[str]
    skipped: tuple[SkippedCharacter, ...]
    skip_reasons: dict[str, int]
    scene_order: dict[str, int]

    def union_scene_ids(self, character_ids: Sequence[str]) -> tuple[str, ...]:
        seen: set[str] = set()
        for cid in character_ids:
            profile = self.by_id.get(cid)
            if profile is not None:
                seen.update(profile.visible_scene_ids)
        return tuple(sorted(seen, key=lambda sid: self.scene_order.get(sid, len(self.scene_order))))


def build_character_index(
    content: ContentJSON, known_ids: Iterable[str] | None = None
) -> CharacterIndex:
    scenes = content.content.scenes
    scene_order = {scene.scene_id: idx for idx, scene in enumerate(scenes)}
    allowed_scenes = (
        frozenset(scene_order) if known_ids is None else frozenset(filter(None, known_ids))
    )

    appearances: dict[str, list[str]] = {}
    for scene in scenes:
        # 单场重复出现的 character_id 只记一次。
        for cid in dict.fromkeys(scene.character_ids):
            if isinstance(cid, str) and cid.strip():
                appearances.setdefault(cid, []).append(scene.scene_id)

    raw_chars = content.content.characters
    id_counts = Counter(
        c.character_id for c in raw_chars if isinstance(c.character_id, str) and c.character_id.strip()
    )
    duplicate_ids = frozenset(cid for cid, count in id_counts.items() if count > 1)
    raw_by_id = {
        c.character_id: c
        for c in raw_chars
        if isinstance(c.character_id, str) and c.character_id.strip() and c.character_id not in duplicate_ids
    }

    eligible: list[CharacterProfile] = []
    usable: list[CharacterProfile] = []
    no_material: list[CharacterProfile] = []
    skipped: list[SkippedCharacter] = []
    reasons: Counter[str] = Counter()

    for order, char in enumerate(raw_chars):
        raw_id = char.character_id if isinstance(char.character_id, str) else ""
        name = _clean(char.name)
        desc = _clean(char.description)
        char_scenes = tuple(appearances.get(raw_id, ())) if raw_id.strip() else ()

        if not raw_id.strip():
            reasons["invalid_id"] += 1
            skipped.append(SkippedCharacter(raw_id, name, "invalid_id", 0))
            continue
        if raw_id in duplicate_ids:
            reasons["duplicate_id"] += 1
            skipped.append(SkippedCharacter(raw_id, name, "duplicate_id", len(char_scenes)))
            continue
        if not name and not desc:
            reasons["missing_name_and_description"] += 1
            skipped.append(
                SkippedCharacter(raw_id, name, "missing_name_and_description", len(char_scenes))
            )
            continue
        if not name:
            reasons["missing_name"] += 1
            skipped.append(SkippedCharacter(raw_id, name, "missing_name", len(char_scenes)))
            continue
        if not desc:
            reasons["missing_description"] += 1
            skipped.append(SkippedCharacter(raw_id, name, "missing_description", len(char_scenes)))
            continue

        visible = tuple(sid for sid in char_scenes if sid in allowed_scenes)
        profile = CharacterProfile(
            character_id=raw_id,
            name=name,
            description=desc,
            order=order,
            scene_ids=char_scenes,
            visible_scene_ids=visible,
        )
        eligible.append(profile)
        if visible:
            usable.append(profile)
        else:
            no_material.append(profile)
            reasons["no_usable_material"] += 1
            skipped.append(SkippedCharacter(raw_id, name, "no_usable_material", len(char_scenes)))

    return CharacterIndex(
        total_count=len(raw_chars),
        eligible=tuple(eligible),
        usable=tuple(usable),
        no_material=tuple(no_material),
        by_id={p.character_id: p for p in eligible},
        raw_by_id=raw_by_id,
        duplicate_ids=duplicate_ids,
        skipped=tuple(skipped),
        skip_reasons=dict(reasons),
        scene_order=scene_order,
    )
