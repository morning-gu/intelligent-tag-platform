"""生成引擎包出口：契约 dataclass、TagProducer 协议、注册表与三种生成器。

分层红线：本包不得 import fastapi（设计文档 §9.4）。协议与注册表定义在
`base` 子模块，此处重导出公共名字；closed / open / websearch 生成器在各自
模块导入时经模块级 register_producer 自动注册，故导入本包后
list_producers() == ["closed", "open", "websearch"] 是预期初始态。

子包结构（四层重构 Task 4）：
- `base`：TagProducer 协议 + 契约 dataclass + 注册表；
- `closed/`：模式 A——producer（封闭提取）/ recall（向量召回）/
  parse（LLM 输出契约解析）；
- `open/`：模式 B——producer（注册入口）+ mtg/（MovieTagGen 移植管线）；
- `websearch/`：模式 C——producer（联网检索 + 抽取）/ targets（遍历
  dir_online 目录按有无标签二分任务）/ prompts / parse（分类 + 新词
  两类输出契约）；
- `review/`：人工审核服务（pre_asset_tag 四动作行操作）；
- `persist`：ProducedTag → pre_asset_tag 删旧插新（不 commit，调用方
  统一提交）；`assemble`：装配两级化（load_assembly_context + build_spec）；
- `results`（Task 6）：ProducedTag ↔ run 目录 results.json 行序列化；
  （原 `repository` 接口模块已随单实现 Protocol 清理删除：run 结果入库
  仓储直用 `capabilities.storage.repositories` 的 Sql 实现，契约语义在
  其类 docstring）。
"""

from tagplatform.services.generation.base import (
    Evidence,
    GenerationPolicy,
    GenerationSpec,
    ProducedTag,
    TagProducer,
    get_producer,
    list_producers,
    register_producer,
)
from tagplatform.services.generation.closed.producer import ClosedTagProducer
from tagplatform.services.generation.open.producer import OpenTagProducer
from tagplatform.services.generation.websearch.producer import WebSearchProducer

__all__ = [
    "ClosedTagProducer",
    "OpenTagProducer",
    "WebSearchProducer",
    "Evidence",
    "GenerationPolicy",
    "GenerationSpec",
    "ProducedTag",
    "TagProducer",
    "get_producer",
    "list_producers",
    "register_producer",
]
