"""开放候选的请求批大小，生产任务和开放评测共用。"""

from dataclasses import dataclass

from tagplatform.settings import OpenBatchSize, Settings


@dataclass(frozen=True)
class OpenGenerationBatch:
    scenes: OpenBatchSize = 1
    directories: OpenBatchSize = 1
    characters: OpenBatchSize = 1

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
        value: "OpenGenerationBatch | dict | tuple[int, ...] | list[int] | None",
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
        if isinstance(value, (tuple, list)):
            if len(value) == 2:
                return cls(scenes=value[0], directories=value[1], characters=defaults.characters)
            if len(value) == 3:
                return cls(scenes=value[0], directories=value[1], characters=value[2])
        raise ValueError(f"不支持的生成合批配置：{value!r}")
