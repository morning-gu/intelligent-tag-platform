"""端到端：上游资产 JSON → 导入 → 开放生成 run → 待审核行。

这条链路是「视频理解部门给资产 → 平台出标签 → 人工审核」的最小闭环，
用 mock LLM/Embedder 固定行为（零网络），断言四件事：
1. 上游格式经 vision 适配器可直接导入，资产/上下文/场景三级行落库；
2. 生成 run（mode=open）在数据集内容上跑通（磁盘正典 + 自动入库）；
3. 产出全部是 `review_status="pending"` 的待审核行（可审核状态）；
4. 证据锚定到上游场景（scene_id + 毫秒区间）——不是空证据。

数据层重构 Task 7：生成走 run 磁盘正典（数据集根 + TaskExecutor
四步序），任务表不再参与。
"""

import json
import tempfile
from pathlib import Path

from conftest import MOCK_EMBEDDER, MOCK_LLM

from tagplatform.capabilities.adapters import get_adapter
from tagplatform.services.content.content_import import import_content
from tagplatform.capabilities.storage.models import MediaAsset, PreAssetTag
from tagplatform.services.generation.open.producer import OpenTagProducer
from tagplatform.services.runs.protocol import read_meta
from tagplatform.settings import Settings
from tagplatform.tasks import GenerationRunParams, TaskExecutor

UPSTREAM = {
    "schema_version": "1.0",
    "asset": {
        "asset_id": "movie_e2e_001",
        "asset_type": "movie",
        "title": "端到端样例",
        "duration_ms": 6_000_000,
        "language": "zh-CN",
    },
    "content": {
        "description": "一名警探在雨夜追查连环失踪案，逐步发现真相与自己有关。",
        "characters": [
            {"character_id": "c1", "name": "陈默", "description": "刑警队长"},
            {"character_id": "c2", "name": "林晚", "description": "失踪者家属"},
        ],
        "scenes": [
            {
                "scene_id": "scene_001",
                "start_ms": 120_000,
                "end_ms": 240_000,
                "description": "仓库对峙，陈默质问林晚为何隐瞒关键线索。",
                "location": "废弃仓库",
                "character_ids": ["c1", "c2"],
                "emotion": [{"name": "紧张"}, {"name": "压抑"}],
                "dialogues": [{
                    "speaker_id": "c1", "speaker_name": "陈默",
                    "text": "你早就知道他在哪，对吗？",
                    "start_ms": 130_000, "end_ms": 133_000,
                    "emotion": {"text_emotion": "愤怒", "voice_emotion": "低沉"},
                }],
                "audio_events": [{
                    "event_type": "background_music", "description": "低频弦乐持续压迫",
                    "start_ms": 120_000, "end_ms": 240_000,
                }],
            },
            {
                "scene_id": "scene_002",
                "start_ms": 240_000,
                "end_ms": 360_000,
                "description": "雨夜追车，霓虹在积水里拉出长条光斑。",
                "emotion": [{"name": "急促"}],
            },
        ],
    },
}


def test_upstream_to_pending_tags(session, tmp_path):
    # 1. 适配 + 导入（服务层内部提交）
    content = get_adapter("vision").adapt(UPSTREAM)
    result = import_content(content, session, None)
    assert result.asset_id == "movie_e2e_001"
    assert len(result.scene_asset_ids) == 2
    assert session.get(MediaAsset, "movie_e2e_001") is not None
    assert session.get(MediaAsset, "movie_e2e_001").content_json is not None

    # 2. run 磁盘正典链路：同一份内容落数据集根，open 生成（workers=0 同步）
    dataset_root = tmp_path / "dataset"
    asset_dir = dataset_root / "data" / "movie_e2e_001"
    asset_dir.mkdir(parents=True)
    (asset_dir / "content.json").write_text(
        json.dumps(UPSTREAM, ensure_ascii=False), encoding="utf-8")
    from tagplatform.capabilities.storage import make_session_factory
    from tagplatform.services.runs.protocol import create_run_dir, write_meta

    output_root = Path(tempfile.mkdtemp(prefix="e2e-outputs-"))
    run_id, run_dir = create_run_dir(output_root / "generation")
    write_meta(run_dir, {"run_id": run_id, "status": "running", "mode": "open",
                         "total": 1, "done": 0, "failed": 0})
    executor = TaskExecutor(
        make_session_factory(session.get_bind()), MOCK_LLM, MOCK_EMBEDDER, 0,
        settings=Settings(output_root=str(output_root)))
    executor.submit_run(run_dir, GenerationRunParams(
        dataset_root=str(dataset_root), asset_ids=["movie_e2e_001"],
        mode="open", policy=None))
    meta = read_meta(run_dir)
    assert meta["status"] == "succeeded", meta["error"]
    assert meta["prompt_version"] == OpenTagProducer.prompt_version

    # 3. 产出是待审核行（人工审核入口可见），不是已定终态
    rows = session.query(PreAssetTag).filter(
        PreAssetTag.asset_id == "movie_e2e_001").all()
    assert len(rows) == 3
    assert {r.review_status for r in rows} == {"pending"}
    assert {r.origin for r in rows} == {"open"}  # 无同名 → 全部新候选
    # 挂载粒度由候选目录的 applicable_scope 决定（默认库含 content/scene/
    # character 三类动态目录，所以允许混合，但每行都必须有合法挂载点）
    assert {r.target_type for r in rows} <= {"content", "scene", "character"}
    assert all(r.target_id for r in rows)

    # 4. 证据锚定在上游场景的时间区间内
    scene_ranges = {(s.time_range.start_ms, s.time_range.end_ms) for s in content.content.scenes}
    for row in rows:
        evidence = json.loads(row.evidence_json)
        assert evidence, "证据不得为空（上游给了场景时间戳）"
        for item in evidence:
            assert (item["start_ms"], item["end_ms"]) in scene_ranges
