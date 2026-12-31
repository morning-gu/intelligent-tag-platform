"""开放候选的请求批大小，生产任务和开放评测共用。"""

from dataclasses import dataclass

from tagplatform.settings import (
    OPEN_BATCH_SIZE_MAX,
    OPEN_BATCH_SIZE_MIN,
    OpenBatchSize,
    Settings,
)


@dataclass(frozen=True)
class OpenGenerationBatch:
    scenes: OpenBatchSize = 1
    directories: OpenBatchSize = 1

    def __post_init__(self):
        for name, value in (
            ("scenes", self.scenes),
            ("directories", self.directories),
        ):
            if type(value) is not int or not (OPEN_BATCH_SIZE_MIN <= value <= OPEN_BATCH_SIZE_MAX):
                raise ValueError(
                    f"合批参数 {name} 须为 {OPEN_BATCH_SIZE_MIN} 到 {OPEN_BATCH_SIZE_MAX} 的整数，当前：{value!r}"
                )

    @classmethod
    def from_settings(cls, settings: Settings) -> "OpenGenerationBatch":
        return cls(
            settings.mtg_scene_batch_size,
            settings.mtg_directory_batch_size,
        )

    @classmethod
    def from_value(
        cls,
        value: "OpenGenerationBatch | dict | None",
        settings: Settings | None = None,
    ) -> "OpenGenerationBatch":
        defaults = cls.from_settings(settings) if settings is not None else cls()
        if value is None:
            return defaults
        if isinstance(value, cls):
            return value
        if isinstance(value, dict):
            # 未知键（如已移除的 characters 旋钮）静默忽略，向后兼容旧请求
            return cls(
                scenes=value.get("scenes", defaults.scenes),
                directories=value.get("directories", defaults.directories),
            )
        raise ValueError(f"不支持的生成合批配置：{value!r}")


def strip_removed_batch_keys(value):
    """请求载荷宽容（2027-01 二期）：characters 合批旋钮已移除，旧请求/
    旧前端载荷仍可能携带该键——dict 载荷里整键剔除（值一律忽略），其余
    校验（scenes/directories 1-16 范围）不变。非 dict 载荷原样返回。

    只在 API 请求模型（pydantic 层）使用：pydantic 对 dataclass 字段默认
    拒绝未知键，不剔键则旧载荷 422；服务内 dict 重放走 from_value，天然
    忽略未知键，无需本函数。"""
    if isinstance(value, dict):
        batch = value.get("generation_batch")
        if isinstance(batch, dict) and "characters" in batch:
            value = {
                **value,
                "generation_batch": {
                    k: v for k, v in batch.items() if k != "characters"
                },
            }
    return value
