"""闭环（closed）生成的候选标签文本块：渲染与拼接。

producer（生成）与 confidence（Ccons 重评）共用本模块，保证两侧拼出的
prompt 结构同构：候选标签块作为 `## 候选标签` 节插入在渲染后正文的
`## 影视内容` 节之前。块内不使用 JSON，逐行给出目录头与每个候选标签的
tag_id、标签名称、标签描述、标签别名（全角冒号分隔字段），便于 LLM 逐
条阅读。

scorer v5（2026-12 拆分）：relevance 腿单次调用打分跨目录的全部候选——
`render_multi_dir_candidate_block` 渲染多目录块（单个 `## 候选标签` 节，
spec §3.3「按 scope 分组，每次调用只传当前 scope 的候选」的目录维度并
集形态）；单目录 `render_candidate_block` 是其在 len(dirs)==1 时的特例
（逐字节同款由测试钉住）。

`group_tags_by_dir`（2026-12-20）：库内 TagDef → dirs 的聚合入口——按目录
分组（首次出现序）、查目录名与描述、拼四字段标签行。整库直选
（closed/direct_select.py）经它把全部可选标签聚成一个标签块；聚合与渲染
分居两个函数，调用方拿到 dirs 后交给 `render_multi_dir_candidate_block`
渲染。

分层红线：本模块不得 import fastapi（设计文档 §9.4）。
"""

from __future__ import annotations

from collections.abc import Iterable

from tagplatform.services.tags.library import (
    DIR_DYNAMIC, DIR_STATIC, SCOPE_CONTENT, TagDef, TagLibrary,
    is_deprecated, is_placeholder)

# 块首节头。producer 与 confidence 拼接后均以此节开始候选区。
_CANDIDATE_HEADER = "## 候选标签"
# 插入锚点：候选块插在此节标题之前（模板渲染后的正文区首节）。
_CONTENT_HEADER = "## 影视内容"


def _one_line(value: str) -> str:
    """压平为单行：换行/连续空白折叠成单个空格。"""
    return " ".join(value.split())


def group_tags_by_dir(
    library: TagLibrary | None,
    tags: Iterable[TagDef],
) -> list[tuple[str, str, list[tuple[str, str, str, tuple[str, ...]]]]]:
    """库内标签按目录聚合为 render_multi_dir_candidate_block 的 dirs。

    tags 每项为 TagDef。目录顺序 = 标签里首次出现的顺序（不是目录表
    序），组内保持输入序；目录名/描述查 library.directory，目录不在库
    里（或调用方没有库，library 为 None）时回退「未分类」+ 空描述——
    目录缺失只降级目录头，不丢标签。返回的标签行为 (tag_id, tag_name,
    description, aliases)；目录头与标签行的文字渲染归
    render_multi_dir_candidate_block。

    消费方：整库直选（closed/direct_select.py）把全部可选标签聚成一个
    标签块。
    """
    grouped: dict[str, list[tuple[str, str, str, tuple[str, ...]]]] = {}
    for tag in tags:
        grouped.setdefault(tag.dir_id, []).append(
            (tag.tag_id, tag.tag_name, tag.description, tag.aliases))
    dirs: list[tuple[str, str, list]] = []
    for dir_id, members in grouped.items():
        directory = (library.directory(dir_id)
                     if library is not None else None)
        dirs.append((
            directory.dir_name if directory else "未分类",
            directory.description if directory else "",
            members,
        ))
    return dirs


def render_multi_dir_candidate_block(
    dirs: list[tuple[str, str, list[tuple[str, str, str, tuple[str, ...]]]]],
) -> str:
    """渲染多目录候选标签块（单个 `## 候选标签` 节头，末尾不带换行）。

    dirs 每项为 (dir_name, dir_description, tags)，tags 每项为
    (tag_id, tag_name, description, aliases)。目录头与标签行格式与
    `render_candidate_block` 完全同款（复用 _one_line）——首个目录紧跟
    节头（与单目录块逐字节一致），后续目录之间空一行分隔；目录描述为
    空则省略该行；标签无别名则省略别名行。目录标签列表为空的目录仍
    渲染目录头（调用方聚合保证有标签，此处不做过滤）。

    消费方（Task 6）：relevance 腿把本批候选按 dir_id 聚合成 dirs 传入
    ——单次调用覆盖多个目录的全部候选（spec §3.3）。
    """
    lines = [_CANDIDATE_HEADER]
    for dir_name, dir_description, tags in dirs:
        if len(lines) > 1:  # 首目录紧贴节头，后续目录空行分隔
            lines.append("")
        lines.append(f"目录：{_one_line(dir_name)}")
        dir_description = _one_line(dir_description)
        if dir_description:
            lines.append(f"目录描述：{dir_description}")
        for tag_id, tag_name, description, aliases in tags:
            lines.append("")
            lines.append(f"- tag_id：{tag_id} 标签名称：{_one_line(tag_name)}")
            lines.append(f"  标签描述：{_one_line(description)}")
            aliases = tuple(_one_line(alias) for alias in aliases
                            if _one_line(alias))
            if aliases:
                lines.append(f"  标签别名：{'、'.join(aliases)}")
    return "\n".join(lines)


def render_candidate_block(
    dir_name: str,
    dir_description: str,
    tags: list[tuple[str, str, str, tuple[str, ...]]],
) -> str:
    """渲染单目录候选标签块（含 `## 候选标签` 节头，末尾不带换行）。

    tags 每项为 (tag_id, tag_name, description, aliases)。目录描述与
    标签描述/别名均单行化；目录描述为空则省略该行；标签无别名则省略
    别名行。实现委托 `render_multi_dir_candidate_block`（单目录特例）
    ——目录头/标签行格式两函数同源，不出现两份漂移的行渲染。
    """
    return render_multi_dir_candidate_block(
        [(dir_name, dir_description, tags)])


def splice_candidate_block(prompt_text: str, block: str) -> str:
    """把候选块插入 prompt_text 的 `## 影视内容` 节之前。

    模板渲染后 `## 影视内容` 之前是导语（以空行结尾），插入结果形如
    「导语\\n\\n候选块\\n\\n## 影视内容 …」。锚点缺失说明模板结构已
    变，抛 ValueError 而非静默追加。
    """
    idx = prompt_text.find(_CONTENT_HEADER)
    if idx < 0:
        raise ValueError(
            f"closed prompt 模板缺少 {_CONTENT_HEADER!r} 节，无法插入候选标签块")
    return prompt_text[:idx] + block + "\n\n" + prompt_text[idx:]


def _is_eligible(library: TagLibrary, tag: TagDef) -> bool:
    """单个标签是否进内容候选（与管线的内容级候选池逐项同口径）。

    原属 closed/direct_select（整库直选对照臂，2026-12-29 退役删除），
    全量召回腿与 llm_recall 的候选校验同用此口径——随退役迁入本模块
    （候选聚合域；recall_strategies/llm_recall 都在本层之上，放这里
    避免两者互相引用成环）。

    - 目录类型 dir_static / dir_dynamic：资产类、联网类来源目录不做内容
      语义判定（与 is_scoring_dir 同口径）；
    - 目录粒度为内容级：场景级/角色级目录的标签不能挂到影片级；
    - 未废弃、非占位名：与向量索引入库时的过滤（library 模块的
      _build_library_index）是同一对判定。
    """
    directory = library.directory(tag.dir_id)
    return (directory is not None
            and directory.dir_type in (DIR_STATIC, DIR_DYNAMIC)
            and library.scope_of(tag.dir_id) == SCOPE_CONTENT
            and not is_deprecated(tag.status)
            and not is_placeholder(tag.tag_name))


def eligible_tags(library: TagLibrary,
                  dir_ids: list[str] | None) -> list[TagDef]:
    """内容候选标签：目录范围（含子目录）内可进候选的标签，保持库序。

    可进候选的判定见 _is_eligible。dir_ids 为空即全库。范围内没有可选
    标签时返回空列表，是否按「未导入标签库」报错由调用方决定。
    """
    return [tag for tag in library.tags_in_dirs(dir_ids)
            if _is_eligible(library, tag)]
