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
    characters: OpenBatchSize = 1

    def __post_init__(self):
        for name, value in (
            ("scenes", self.scenes),
            ("directories", self.directories),
            ("characters", self.characters),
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
            settings.mtg_character_batch_size,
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
            return cls(
                scenes=value.get("scenes", defaults.scenes),
                directories=value.get("directories", defaults.directories),
                characters=value.get("characters", defaults.characters),
            )
        raise ValueError(f"不支持的生成合批配置：{value!r}")
