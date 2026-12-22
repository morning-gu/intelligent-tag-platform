"""记录同一批生产中，每个模型阶段的首个成功请求与原始回答。"""

from __future__ import annotations

import json
import logging
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Lock

from tagplatform.capabilities.llm.client import LLMResponse

logger = logging.getLogger(__name__)
# 同一进程可以并发运行多个批次，更新一组文件时串行写入。
_WRITE_LOCK = Lock()


class PromptSampleBatch:
    """由一次批量生成请求共享，各阶段独立认领一个样本。"""

    def __init__(self, directory: str):
        self._directory = Path(directory)
        self._captured: set[str] = set()

    def capture(
        self,
        stage: str,
        client,
        messages: list[dict],
        run_id: str,
        response: LLMResponse,
        *,
        tools: list[dict] | None = None,
    ) -> None:
        if not response.ok:
            return
        with _WRITE_LOCK:
            if stage in self._captured:
                return
            try:
                example = {
                    "run_id": run_id,
                    "model": getattr(client, "model", None),
                    "messages": messages,
                }
                if tools:
                    example["tools"] = tools
                if response.tool_calls:
                    example["tool_calls"] = response.tool_calls
                result_text = (
                    response.content
                    if response.content
                    else (_serialize({"tool_calls": response.tool_calls}) if response.tool_calls else "")
                )
                files = {
                    f"{stage}_template.json": _serialize({"system": messages[0]["content"]}),
                    f"{stage}_result.txt": result_text,
                    f"{stage}_example.json": _serialize(example),
                }
                self._directory.mkdir(parents=True, exist_ok=True)
                with TemporaryDirectory(dir=self._directory, prefix=".sample-") as temp:
                    staging = Path(temp)
                    for name, value in files.items():
                        (staging / name).write_text(value, encoding="utf-8", newline="")
                    for name in files:
                        (staging / name).replace(self._directory / name)
                self._captured.add(stage)
            except (OSError, TypeError, ValueError) as exc:
                logger.warning("生产提示词样本写入失败 stage=%s run=%s: %s", stage, run_id, exc)


def _serialize(data: dict) -> str:
    return json.dumps(data, ensure_ascii=False, indent=2) + "\n"
