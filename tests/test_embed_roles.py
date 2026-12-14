"""嵌入 role 的调用点契约（目录标签 = passage，检索方 = query）。"""

from conftest import MOCK_EMBEDDER, MOCK_LLM
from tagplatform.services.generation.base import GenerationPolicy, GenerationSpec
from tests.library_fixture import add_tags

from tagplatform.services.generation.closed.recall import recall_candidates
from tagplatform.services.generation.open.producer import OpenTagProducer
from tagplatform.services.tags.library import try_load_library


class RecordingEmbedder:
    """透传 MOCK_EMBEDDER 并记录每次 embed 调用的 (role, texts)。"""

    name, dim = MOCK_EMBEDDER.name, MOCK_EMBEDDER.dim
    # 让索引缓存键与 MOCK_EMBEDDER 一致（向量相同，避免重复嵌入）
    model_name = getattr(MOCK_EMBEDDER, "model_name", None)

    def __init__(self):
        self.calls: list[tuple[str, list[str]]] = []

    def embed(self, texts, *, role):
        self.calls.append((role, list(texts)))
        return MOCK_EMBEDDER.embed(texts, role=role)

    def roles(self) -> list[str]:
        return [role for role, _texts in self.calls]

    def texts_by_role(self, role: str) -> list[str]:
        return [text for r, texts in self.calls if r == role for text in texts]


def test_recall_embeds_content_as_query():
    """内容查询 = query；库内标签名 = passage。"""
    add_tags([{"tag_id": "tag_role_1", "dir_id": "dir_theme",
               "tag_name": "雨夜追击", "tag_type": "val_fixed",
               "description": "雨夜中的追击", "status": "active"}])
    library = try_load_library()
    rec = RecordingEmbedder()
    recall_candidates(library, rec, ["雨夜中警方展开追击"], top_k=3)
    assert "query" in rec.roles()
    assert rec.texts_by_role("query") == ["雨夜中警方展开追击"]
    assert "雨夜追击。雨夜中的追击" in rec.texts_by_role("passage")


def test_open_producer_embeds_candidates_as_query(content_fixture, tmp_path):
    from tagplatform.settings import Settings

    film = content_fixture
    film.content.scenes.append(film.content.scenes[0].model_copy(update={"scene_id": "second"}))
    spec = GenerationSpec("t", "a", film, GenerationPolicy(dir_ids=["dir_theme"]),
                          "", "r", library=try_load_library())
    rec = RecordingEmbedder()
    OpenTagProducer().produce(spec, MOCK_LLM, rec, report_dir=tmp_path,
                              settings=Settings(use_mock_llm=True, mtg_modalities="script",
                                                open_library_enabled=True))
    assert set(rec.roles()) <= {"query", "passage"}
    names = rec.texts_by_role("query")
    assert {"多线叙事", "情感张力", "人物冲突", "情绪对峙"} <= set(names)
    assert len(names) == len(set(names))  # 库对齐复用聚类阶段的向量
