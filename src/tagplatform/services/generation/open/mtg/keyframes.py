"""开放生成用本片场景帧装配多模态输入，按场景轮流分配全片帧预算。"""
from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path

from tagplatform.schemas import ContentJSON
from tagplatform.services.content.frames import read_scene_frames


@dataclass(frozen=True)
class SceneFrames:
    """单场景的帧装配结果（frames 可为空：该场景无可用帧）。"""

    scene_id: str
    start_ms: int
    end_ms: int
    frames: tuple[Path, ...]


def _cap_frames(plans: list[SceneFrames], max_frames: int) -> list[SceneFrames]:
    """帧总数上限：先给每个场景第 1 张，再回填第 2 张，直到用满预算。"""
    if max_frames <= 0:
        return [SceneFrames(p.scene_id, p.start_ms, p.end_ms, ()) for p in plans]
    picked: dict[str, list[Path]] = {p.scene_id: [] for p in plans}
    total = 0
    round_index = 0
    while total < max_frames:
        added = False
        for plan in plans:
            if total >= max_frames:
                break
            if len(picked[plan.scene_id]) >= len(plan.frames):
                continue
            picked[plan.scene_id].append(plan.frames[len(picked[plan.scene_id])])
            total += 1
            added = True
        round_index += 1
        if not added or round_index > 8:
            break
    return [SceneFrames(p.scene_id, p.start_ms, p.end_ms,
                        tuple(picked[p.scene_id])) for p in plans]


def plan_scene_frames(
    content: ContentJSON, asset_dir: Path | None, per_scene: int = 2, max_frames: int = 24,
) -> dict[str, tuple[Path, ...]]:
    """从 content.json 同目录取帧，先限每场景张数，再按全片预算截取。"""
    by_scene = read_scene_frames(asset_dir)
    if not by_scene:
        return {}
    plans = [
        SceneFrames(scene.scene_id, scene.time_range.start_ms, scene.time_range.end_ms,
                    by_scene.get(scene.scene_id, ())[:per_scene])
        for scene in content.content.scenes
    ]
    planned = {p.scene_id: p.frames for p in _cap_frames(plans, max_frames)}
    return planned if any(planned.values()) else {}
