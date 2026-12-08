"""内容域包出口：数据集读助手/帧定位/入库（媒体与导入链已下线）。

数据层重构 Task 8：内容资产登记链（media 上传、asset_build、
content_import、movie_import 导入流程、reset、assets 构建包、
content_template 模板形态）随「内容管理切数据集浏览」整段下线；
本包只剩跨域共享的纯读助手与入库动作（ingest 待 Task 9 治理改造）。

分层红线：本包不得 import fastapi（设计文档 §9.4）。

- `content_io`：存储形态与读取（`load_content` 判别两种形态返回
  ContentJSON）——**跨域共享的领域工具**，generation/eval 任何服务可自由
  import（services 包 docstring 的领域库例证之一）；
- `dataset`：数据集目录的 content 纯读助手（`load_dataset_content` 读
  单份 content.json 含 speak_id→speaker_id 改名；`DatasetReader` 扫
  `data/<asset_id>/content.json` 布局的资产）——同样跨域共享（数据层
  重构 Task 5 从 eval 收编，eval/generation 只此一份读入口；Task 8 起
  API 层数据集浏览也走这里）；
- `frames`：帧文件纯助手（`resolve_scene_frames` 多根目录自动定位场景帧、
  `pick_keyframes` shot 区间等距取关键帧——Task 8 自 movie_import /
  assets.builder 迁入，闭环 producer 与开放 mtg keyframes 共用）；
- `ingest`：入库动作（审核通过的新标签/新别名写 `tag_define` + 变更日志）
  ——写侧服务操作；别名解析复用 `services.tags.library.parse_aliases`
  （Task 9 统一双解析器，JSON 优先 + 坏 JSON 回落逗号切分）。

公共名字都在子模块（`tagplatform.services.content.dataset` 等），
本包不做重导出——消费方统一从子模块 import 保持 import 图可读。
"""
