"""选中模态的可见材料。场景头提供引用标识，自身不构成证据。"""

from collections.abc import Sequence
from dataclasses import dataclass, field

from tagplatform.schemas import ContentJSON
from tagplatform.schemas.content import Scene
from tagplatform.services.content.characters import (
    CharacterIndex,
    CharacterProfile,
    build_character_index,
)

ALL_MODALITIES = frozenset(("script", "dialogue", "video"))


def _text(value):
    return value.strip() if isinstance(value, str) else ""


def _line(name, value, depth=0):
    value = _text(value)
    if not value:
        return ""
    return "  " * depth + "- " + (name + "：" if name else "") + value


def _join(lines):
    return "\n".join(filter(None, lines))


def render_film_overview(content: ContentJSON) -> str:
    title = _text(content.asset.title)
    return _join(
        [
            _line("影片", f"《{title}》" if title else ""),
            _line("剧情梗概", content.content.summary),
        ]
    )


def render_film_background(content: ContentJSON) -> str:
    overview = render_film_overview(content)
    cast = []
    for c in content.content.characters:
        if name := _text(c.name):
            cast.append(_line(name, c.description, 1) or _line("", name, 1))
    return _join([overview, *(["- 人物：", *cast] if cast else [])])


def render_target_characters(
    characters: Sequence[CharacterProfile], *, include_description: bool = True
) -> str:
    lines = ["## 目标角色"]
    for char in characters:
        lines.append(f"- 姓名：{char.name}")
        if include_description and char.description:
            lines.append(f"  - 描述：{char.description}")
        lines.append("  - 出场场景：" + "、".join(char.visible_scene_ids))
    return "\n".join(lines)


def _dialogues(scene):
    for d in scene.dialogues:
        if text := _text(d.text):
            speaker = _text(d.speaker_name) or _text(d.speaker)
            yield speaker, _text(d.emotion.text_emotion) if d.emotion else "", text


def _details(scene, active):
    speech = list(_dialogues(scene)) if "dialogue" in active else []
    if "script" in active:
        yield _line("剧情描述", scene.description, 1)
        yield _line("场景氛围", "、".join(filter(None, map(_text, scene.emotions))), 1)
        moods = [
            (_text(c.character), _text(c.emotion))
            for c in scene.character_emotions
            if _text(c.character) and _text(c.emotion)
        ]
        if not moods:
            inferred = {}
            for speaker, tone, _ in speech:
                if speaker and tone:
                    inferred.setdefault(speaker, tone)
            moods = list(inferred.items())
        yield _line("人物情绪", "、".join(f"{n}（{t}）" for n, t in moods), 1)
        yield _line("地点", scene.location, 1)
        yield _line("背景音乐", scene.background_music, 1)
    if speech:
        yield "  - 台词："
        for speaker, tone, text in speech:
            prefix = speaker + (f"（{tone}）" if tone else "")
            yield _line(prefix if speaker else "", text if speaker else prefix + text, 2)


def render_scene(scene: Scene, active=ALL_MODALITIES) -> str:
    return _join([_line("场景", scene.scene_id), *_details(scene, active)])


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
    text: str
    parts: tuple
    known_ids: frozenset[str]
    background: str = ""
    scene_texts: tuple[tuple[str, str], ...] = ()
    overview: str = ""
    script_enabled: bool = True
    _content: ContentJSON | None = field(default=None, repr=False, compare=False)
    _characters: CharacterIndex | None = field(default=None, repr=False, compare=False)

    @property
    def characters(self) -> CharacterIndex | None:
        if self._characters is None and self._content is not None:
            object.__setattr__(
                self, "_characters", build_character_index(self._content, self.known_ids)
            )
        return self._characters

    @classmethod
    def build(cls, content, modalities, frames=()):
        active = ALL_MODALITIES if modalities is None else set(modalities)
        script_enabled = "script" in active
        parts = tuple(frames or ()) if "video" in active else ()
        framed = {sid for p in parts if (sid := _frame_scene_id(p))}
        overview = render_film_overview(content) if script_enabled else ""
        background = render_film_background(content) if script_enabled else ""
        lines = ["## 影片背景", background] if background else []
        visible = set()
        scene_texts = []
        if content.content.scenes:
            lines.append("## 全片场景材料")
        for scene in content.content.scenes:
            rendered = render_scene(scene, active)
            scene_texts.append((scene.scene_id, rendered))
            if scene.scene_id in framed or "\n" in rendered:
                visible.add(scene.scene_id)
            lines.append(rendered)
        visible_ids = frozenset(visible)
        return cls(
            _join(lines),
            parts,
            visible_ids,
            background,
            tuple(scene_texts),
            overview,
            script_enabled,
            _content=content,
        )

    def for_scenes(self, scene_ids) -> "FilmMaterial":
        allowed = frozenset(filter(None, scene_ids))
        selected = tuple((sid, text) for sid, text in self.scene_texts if sid in allowed)
        lines = ["## 影片背景", self.background] if self.background else []
        if selected:
            lines.append("## 场景材料")
            lines.extend(text for _, text in selected)
        return FilmMaterial(
            _join(lines),
            _filter_frame_parts(self.parts, allowed),
            self.known_ids & allowed,
            self.background,
            selected,
            self.overview,
            self.script_enabled,
            _characters=self._characters,
        )

    def for_characters(
        self, character_ids: Sequence[str], *, scene_heading: str = "角色出场场景材料"
    ) -> CharacterMaterial:
        index = self.characters
        if index is None:
            raise ValueError("当前影片材料未建立角色索引")
        requested = list(dict.fromkeys(character_ids))
        missing = [cid for cid in requested if cid not in index.by_id]
        if missing:
            raise ValueError(f"无效或不合格的目标角色：{', '.join(missing)}")
        batch_chars = tuple(
            sorted((index.by_id[cid] for cid in requested), key=lambda c: c.order)
        )
        name_by_id = {c.character_id: c.name for c in batch_chars}
        id_by_name: dict[str, str] = {}
        for c in batch_chars:
            if c.name in id_by_name:
                raise ValueError(f"本批目标角色存在重名：{c.name}")
            id_by_name[c.name] = c.character_id
        union_ids = index.union_scene_ids([c.character_id for c in batch_chars])
        allowed = frozenset(union_ids)
        selected = tuple((sid, text) for sid, text in self.scene_texts if sid in allowed)
        blocks = []
        if self.overview:
            blocks.append("## 影片背景\n" + self.overview)
        if batch_chars:
            blocks.append(
                render_target_characters(batch_chars, include_description=self.script_enabled)
            )
        if selected:
            blocks.append("\n".join([f"## {scene_heading}", *(text for _, text in selected)]))
        sub_material = FilmMaterial(
            "\n\n".join(blocks),
            _filter_frame_parts(self.parts, allowed),
            self.known_ids & allowed,
            self.overview,
            selected,
            self.overview,
            self.script_enabled,
            _characters=index,
        )
        return CharacterMaterial(
            material=sub_material,
            characters=batch_chars,
            name_by_id=name_by_id,
            id_by_name=id_by_name,
            scene_ids=tuple(sid for sid, _ in selected),
        )


def messages(system, body):
    return [dict(role="system", content=system), dict(role="user", content=body)]
