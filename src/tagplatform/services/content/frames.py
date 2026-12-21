"""从影片 content.json 同级的 frames/ 读取场景帧。"""
from __future__ import annotations

import base64
import re
from pathlib import Path

_FRAME_NAME = re.compile(r"(.+)_frame_(\d+)\.(?:jpe?g|png)", re.IGNORECASE)


_SHORT_FRAME_NAME = re.compile(r"(scene_\d+)_(\d+)\.(?:jpe?g|png)", re.IGNORECASE)


def read_scene_frames(asset_dir: Path | None, *, allow_short_name=False) -> dict[str, tuple[Path, ...]]:
    """按场景 ID 分组，每组按文件名里的帧序号排列。"""
    if asset_dir is None:
        return {}
    by_scene: dict[str, dict[int, Path]] = {}
    try:
        for path in (asset_dir / "frames").iterdir():
            match = _FRAME_NAME.fullmatch(path.name)
            if not match and allow_short_name:
                match = _SHORT_FRAME_NAME.fullmatch(path.name)
            if match and path.is_file():
                scene_id, index = match.groups()
                # 同一帧存在两种命名时优先使用标准文件，避免重复占用帧预算。
                frames = by_scene.setdefault(scene_id, {})
                n = int(index)
                if n not in frames or _FRAME_NAME.fullmatch(path.name):
                    frames[n] = path
    except OSError:
        return {}
    return {scene_id: tuple(items[n] for n in sorted(items))
            for scene_id, items in by_scene.items()}


def encode_image(path: Path) -> str:
    """图片 → data URL（沿用资产生成链路的编码方式）。"""
    suffix = path.suffix.lower().lstrip(".") or "jpeg"
    return f"data:image/{suffix};base64,{base64.b64encode(path.read_bytes()).decode()}"


def keyframe_parts(scene_id: str, order: int | str, total: int | str,
                   image_url: str) -> list[dict]:
    return [
        {"type": "text", "text": f"〔关键帧〕{scene_id} 第 {order}/{total} 张"},
        {"type": "image_url", "image_url": {"url": image_url}},
    ]
