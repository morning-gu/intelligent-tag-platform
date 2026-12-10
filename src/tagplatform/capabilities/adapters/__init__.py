"""内容来源格式转换包（能力层）。

本包仅承载 `vision` 子模块：上游（视频理解部门）长视频理解 JSON →
平台统一 `ContentJSON` 的格式转换。调用方直连纯函数
`tagplatform.capabilities.adapters.vision.to_content_json`（生产唯一入口
是 `services/content/content_io.py`），不提供适配器协议或注册表。

分层红线：本包不得 import fastapi（设计文档 §9.4）。

能力层定位（四层重构 Task 2）：本包是内容格式转换技术能力，内容导入
的业务流程（校验/落库/批次）不在本层；防滑坡规则：流程编排、算法、
领域规则禁止入层，业务知识上限 = schema 常量。
"""
