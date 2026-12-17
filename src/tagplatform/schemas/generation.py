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
            getattr(settings, "mtg_character_batch_size", 1),
        )
