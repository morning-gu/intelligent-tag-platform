"""选中模态的可见材料。场景头提供引用标识，自身不构成证据。"""

from dataclasses import dataclass

from tagplatform.schemas import ContentJSON
from tagplatform.schemas.content import Scene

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


def render_film_background(content: ContentJSON) -> str:
    title = _text(content.asset.title)
    rows = [
        _line("影片", f"《{title}》" if title else ""),
        _line("剧情梗概", content.content.summary),
    ]
    cast = []
    for c in content.content.characters:
        if name := _text(c.name):
            cast.append(_line(name, c.description, 1) or _line("", name, 1))
    return _join([*rows, *(["- 人物：", *cast] if cast else [])])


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
    span = scene.time_range
    suffix = f"（{span.start_ms}-{span.end_ms}ms）" if span else ""
    return _join([_line("场景", scene.scene_id + suffix), *_details(scene, active)])


def _frame_scene_id(part: dict) -> str | None:
    if (
        isinstance(part, dict)
        and part.get("type") == "text"
        and isinstance(part.get("text"), str)
        and part["text"].startswith("〔关键帧〕")
    ):
        return part["text"].removeprefix("〔关键帧〕").rsplit(" 第 ", 1)[0]
    return None


def _filter_frame_parts(parts: tuple, allowed: frozenset[str]) -> tuple:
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
class FilmMaterial:
    text: str
    parts: tuple
    known_ids: frozenset[str]

    @classmethod
    def build(cls, content, modalities, frames=(), *, scene_ids=None):
        active = ALL_MODALITIES if modalities is None else set(modalities)
        parts = tuple(frames or ()) if "video" in active else ()
        allowed_scenes = frozenset(scene_ids) if scene_ids is not None else None
        if allowed_scenes is not None and parts:
            parts = _filter_frame_parts(parts, allowed_scenes)
        framed = {sid for p in parts if (sid := _frame_scene_id(p)) is not None}
        lines = []
        if "script" in active and (bg := render_film_background(content)):
            lines += ["## 影片背景", bg]
        visible = set()
        scenes = (
            [s for s in content.content.scenes if s.scene_id in allowed_scenes]
            if allowed_scenes is not None
            else list(content.content.scenes)
        )
        if scenes:
            lines.append("## 场景材料" if allowed_scenes is not None else "## 全片场景材料")
        for scene in scenes:
            rendered = render_scene(scene, active)
            if scene.scene_id in framed or "\n" in rendered:
                visible.add(scene.scene_id)
            lines.append(rendered)
        return cls(_join(lines), parts, frozenset(visible))


def messages(system, body):
    return [dict(role="system", content=system), dict(role="user", content=body)]
