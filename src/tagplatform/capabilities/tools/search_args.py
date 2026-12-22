"""供函数调用使用的公共搜索参数，站点和供应商选项由调用方设置。"""

from pydantic import BaseModel, ConfigDict, Field

DEFAULT_MAX_RESULTS = 10


class SearchArgs(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True, str_strip_whitespace=True)

    query: str = Field(min_length=1, description="检索查询词")
    max_results: int = Field(default=DEFAULT_MAX_RESULTS, ge=1, le=50, description="返回条数")
