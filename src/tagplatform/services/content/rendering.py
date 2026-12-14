"""生成与评审共同使用的可见影片材料。"""
from tagplatform.schemas import ContentJSON
from tagplatform.schemas.content import Scene

ALL_MODALITIES = frozenset({"video", "script", "dialogue"})


def _clean(value: str | None) -> str:
    return (value or "").strip()


def render_film_background(content: ContentJSON) -> str:
    lines = []
    if title := _clean(content.asset.title):
        lines.append(f"- 影片：《{title}》")
    if summary := _clean(content.content.summary):
        lines.append(f"- 剧情梗概：{summary}")
    cast = []
    for character in content.content.characters:
        if name := _clean(character.name):
            desc = _clean(character.description)
            cast.append(f"  - {name}" + (f"：{desc}" if desc else ""))
    if cast:
        lines.extend(["- 人物：", *cast])
    return "\n".join(lines)


def render_scene(scene: Scene, active=ALL_MODALITIES) -> str:
    span = scene.time_range
    lines = [f"- 场景：{scene.scene_id}" + (f"（{span.start_ms}-{span.end_ms}ms）" if span else "")]
    dialogue = []
    tones = {}
    if "dialogue" in active:
        for d in scene.dialogues:
            if not (text := _clean(d.text)):
                continue
            speaker = _clean(d.speaker_name) or _clean(d.speaker)
            tone = _clean(d.emotion.text_emotion if d.emotion else None)
            if speaker and tone:
                tones.setdefault(speaker, tone)
            who = speaker + (f"（{tone}）" if tone else "")
            dialogue.append(f"    - {who}{'：' if speaker else ''}{text}")
    if "script" in active:
        moods = "、".join(x.strip() for x in scene.emotions if _clean(x))
        pairs = [(_clean(e.character), _clean(e.emotion)) for e in scene.character_emotions
                 if _clean(e.character) and _clean(e.emotion)]
        emotions = "、".join(f"{name}（{tone}）" for name, tone in pairs or tones.items())
        for label, value in (("剧情描述", scene.description), ("场景氛围", moods),
                             ("人物情绪", emotions), ("地点", scene.location),
                             ("背景音乐", scene.background_music)):
            if text := _clean(value):
                lines.append(f"  - {label}：{text}")
    if dialogue:
        lines.extend(["  - 台词：", *dialogue])
    return "\n".join(lines)


def render_content(content: ContentJSON, modalities=None, *, scenes=None, heading="全片场景材料") -> str:
    active = ALL_MODALITIES if modalities is None else frozenset(modalities)
    parts = []
    if "script" in active and (background := render_film_background(content)):
        parts.append(f"## 影片背景\n{background}")
    rows = [render_scene(s, active) for s in (content.content.scenes if scenes is None else scenes)]
    if rows:
        parts.append(f"## {heading}\n" + "\n".join(rows))
    return "\n\n".join(parts)


def scoring_scene_ids(content: ContentJSON, modalities, frame_parts: list[dict] | None) -> set[str]:
    active = ALL_MODALITIES if modalities is None else frozenset(modalities)
    framed = {p["text"].removeprefix("〔关键帧〕").rsplit(" 第 ", 1)[0] for p in frame_parts or []
              if p.get("type") == "text" and p["text"].startswith("〔关键帧〕")} if "video" in active else set()
    return {s.scene_id for s in content.content.scenes
            if s.scene_id in framed or "\n" in render_scene(s, active)}


def messages(system: str, body: str, frames=()) -> list[dict]:
    user = [{"type": "text", "text": body}, *frames] if frames else body
    return [{"role": "system", "content": system}, {"role": "user", "content": user}]
