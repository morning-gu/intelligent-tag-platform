import json

import pytest

from tagplatform.services.tags.open_scoring import (
    ScoringItem,
    Target,
    batch_by_unique_tag,
    build_open_scoring_messages,
    parse_reviews,
)

FILM_TARGET = Target("content", "asset")
ITEM = ScoringItem("internal", "短词", "释义", "content", "方向/路径", "定义", FILM_TARGET)
IDS = {"s_01", "s_010", "s_2"}


def quality_review(bid=1, semantics=4, values=(4, 3, 2)):
    return dict(
        id=bid,
        semantics=dict(score=semantics, reason="依据"),
        presentation=dict(score=values[0], reason="理由"),
        search=dict(score=values[1], reason="理由"),
        recommendation=dict(score=values[2], reason="理由"),
        confidence=0.9,
    )


def quality_reply(body):
    import re
    from tagplatform.capabilities.llm.client import LLMResponse

    nums = re.findall(r"^- 候选编号：(\d+)$", body, re.M)
    return LLMResponse(
        json.dumps({"reviews": [quality_review(int(n)) for n in nums]}),
        {"prompt_tokens": 10, "completion_tokens": 5},
        {},
        True,
    )


def review(
    tag="短词", relevance=4, semantics=4, values=(4, 3, 2), ids=("s_2",), reason="见s_01和s_010"
):
    return dict(
        tag=tag,
        relevance=dict(score=relevance, reason=reason),
        semantics=dict(score=semantics, reason="依据"),
        presentation=dict(score=values[0], reason="理由"),
        search=dict(score=values[1], reason="理由"),
        recommendation=dict(score=values[2], reason="理由"),
        confidence=0.9,
    )


def parse(*rows, items=(ITEM,)):
    return parse_reviews(json.dumps({"reviews": rows}), items, IDS)


def test_evidence_and_mapping():
    other = ScoringItem("two", "短词扩展", "释义", "scene", None, None, FILM_TARGET)
    dup = ScoringItem("three", "短 词", "释义", "scene", None, None, FILM_TARGET)
    assert batch_by_unique_tag([ITEM, dup, other], lambda i: i.tag) == [[ITEM, other], [dup]]
    assert "internal" not in str(build_open_scoring_messages("材料", [ITEM]))
    result = parse(
        review(other.tag, reason="s_010 s_012 s_01-extra"),
        review(reason="xx s_2 s_010 s_2 s_01"),
        items=[ITEM, other],
    )
    assert result["internal"].evidence_scene_ids == ("s_2", "s_010", "s_01")
    assert result["two"].evidence_scene_ids == ("s_010",)
    assert result["two"].score_pass
    assert not parse(review("短词扩展"))
    assert not parse(review(), review())


@pytest.mark.parametrize(
    "kw, expected",
    [
        ({}, True),
        (dict(relevance=3), False),
        (dict(semantics=3), False),
        (dict(values=(4, 1, 1)), True),
        (dict(values=(3, 3, 3)), True),
        (dict(reason="仅s_2"), False),
        (dict(relevance=None), None),
        (dict(semantics=5, relevance=5.0, values=(5, 5, 5)), True),
    ],
)
def test_decision(kw, expected):
    assert parse(review(**kw))["internal"].score_pass is expected


@pytest.mark.parametrize("bad", [0, True, 4.5, "5", 6])
def test_invalid_score(bad):
    assert not parse(review(relevance=bad))
    assert not parse(review(values=(bad, 4, 4)))


def test_wrapped_review_requires_one_complete_object():
    raw = json.dumps({"reviews": [review(values=(4.0, 3, 2))]})
    assert parse_reviews(f"评分如下：```json{raw}```", [ITEM], IDS)["internal"].score_pass
    for broken in (raw[:-1], raw + raw, None):
        assert not parse_reviews(broken, [ITEM], IDS)


def test_missing_definition():
    item = ScoringItem("id", ITEM.tag, "", "content", None, None, FILM_TARGET)
    for score in [1, 2, 3, 4, 5]:
        verdict = parse(review(semantics=score), items=[item])["id"]
        assert verdict.semantics == (score if score < 3 else None)


@pytest.mark.parametrize("independent", [True, False])
def test_blind_protocol_recovery(content_fixture, independent):
    import re
    from types import SimpleNamespace

    from tagplatform.capabilities.llm.client import LLMResponse
    from tagplatform.services.content.rendering import FilmMaterial
    from tagplatform.services.eval.open_review import review_movie_tags
    from tagplatform.services.generation.open.judge import judge_candidates
    from tagplatform.services.generation.open.types import OpenCandidate

    film = content_fixture
    film.content.scenes = [
        film.content.scenes[0].model_copy(update={"scene_id": sid}) for sid in sorted(IDS)
    ]
    names = ["重名", "次词", "漏判", "重名", "孤证"]
    calls = []

    class Client:
        def complete(self, messages, run_id, json_mode=True):
            assert all(word not in str(messages) for word in ["机密", "web_generic", "上次评分"])
            if messages[0]["content"].startswith("## 开放标签纯文本质量评分"):
                assert "场景：" not in messages[-1]["content"]
                return quality_reply(messages[-1]["content"])
            tags = re.findall(r"^- 标签：(.+)$", messages[-1]["content"], re.M)
            assert len(set(tags)) == len(tags)
            calls.append(tags)
            rows = []
            for name in reversed(tags):
                if len(tags) > 1 and name == "漏判":
                    continue
                reason = (
                    "s_010 s_012"
                    if name == "孤证"
                    else ("s_2、s_010、s_01" if name == "次词" else "s_01和s_010")
                )
                rows.append(review(name, reason=reason))
            return LLMResponse(json.dumps(dict(reviews=rows)), {}, {}, True)

    if independent:
        data = [
            dict(
                name=t,
                desc="词义",
                target_type="content",
                judge_reference="上次评分",
                reason="机密",
                scenes=list(IDS),
            )
            for t in names
        ]
        result = review_movie_tags(Client(), film, data, run_id="r", modalities={"script"})
        output = [(v["pass"], tuple(v["evidence_scene_ids"])) for v in result]
    else:
        spec = SimpleNamespace(run_id="r", prompt_samples=None)
        data = [
            OpenCandidate(
                str(i), t, "词义", "机密", "方向", "定义", tuple(IDS), "机密", "web_generic", "content", FILM_TARGET
            )
            for i, t in enumerate(names)
        ]
        material = FilmMaterial.build(film, {"script"}, None)
        result = judge_candidates(spec, Client(), data, material, (0.3, 0.4, 0.3), {})
        output = [
            (result[str(i)].score_pass, result[str(i)].evidence_scene_ids)
            for i in range(len(names))
        ]
    assert ["漏判"] in calls and sum("孤证" in c for c in calls) == 1
    assert output == [
        (True, ("s_01", "s_010")),
        (True, ("s_2", "s_010", "s_01")),
        (True, ("s_01", "s_010")),
        (True, ("s_01", "s_010")),
        (False, ("s_010",)),
    ]


def test_judge_splits_failed_batch_and_recovers(content_fixture):
    import re
    from types import SimpleNamespace

    from tagplatform.capabilities.llm.client import LLMResponse
    from tagplatform.services.content.rendering import FilmMaterial
    from tagplatform.services.generation.open.judge import JudgeError, judge_candidates
    from tagplatform.services.generation.open.types import OpenCandidate

    film = content_fixture
    film.content.scenes = [
        film.content.scenes[0].model_copy(update={"scene_id": sid}) for sid in sorted(IDS)
    ]
    spec = SimpleNamespace(run_id="r", prompt_samples=None)
    data = [
        OpenCandidate(str(i), name, "词义", "d", "方向", "定义", tuple(IDS), "理由", "stage1", "content", FILM_TARGET)
        for i, name in enumerate(["甲", "乙", "丙", "丁"])
    ]
    material = FilmMaterial.build(film, {"script"}, None)
    calls = []

    class SplitClient:
        def complete(self, messages, run_id, json_mode=True):
            if messages[0]["content"].startswith("## 开放标签纯文本质量评分"):
                return quality_reply(messages[-1]["content"])
            tags = re.findall(r"^- 标签：(.+)$", messages[-1]["content"], re.M)
            calls.append(tags)
            if len(tags) > 2:
                return LLMResponse("", {}, {"timeout_type": "total"}, False)
            return LLMResponse(
                json.dumps({"reviews": [review(tag) for tag in tags]}), {}, {}, True
            )

    audit = {}
    verdicts = judge_candidates(spec, SplitClient(), data, material, (0.3, 0.4, 0.3), audit)
    assert calls[0] == ["甲", "乙", "丙", "丁"]
    assert sorted(calls[1:]) == sorted([["甲", "乙"], ["丙", "丁"]])
    assert set(verdicts) == {"0", "1", "2", "3"}
    assert audit["trace"]["salvaged"] == 4

    fail_calls = []

    class AlwaysTimeoutClient:
        max_retries = 2
        def complete(self, messages, run_id, json_mode=True):
            if messages[0]["content"].startswith("## 开放标签纯文本质量评分"):
                return quality_reply(messages[-1]["content"])
            tags = re.findall(r"^- 标签：(.+)$", messages[-1]["content"], re.M)
            fail_calls.append(tags)
            return LLMResponse("", {}, {"error": "timeout"}, False)

    with pytest.raises(JudgeError):
        judge_candidates(spec, AlwaysTimeoutClient(), data[:2], material, (0.3, 0.4, 0.3), {})
    assert fail_calls == [["甲", "乙"]] * 2


@pytest.mark.parametrize("production", [True, False])
@pytest.mark.parametrize("failure", [
    "missing", "length", "protocol", "context", "fixed_context", "auth", "read", "429", "503", "total",
])
def test_shared_batch_recovery(production, failure):
    from types import SimpleNamespace
    from tagplatform.capabilities.llm.client import LLMResponse
    from tagplatform.capabilities.llm.scheduling import run_sync
    from tagplatform.capabilities.prompts.open_review import OPEN_SCORING_RETRY_HINT
    from tagplatform.services.tags.open_scoring.recovery import score

    items = [ScoringItem(str(i), f"词{i}", "词义", "scene", None, None, FILM_TARGET) for i in range(20)]
    material = SimpleNamespace(known_ids=IDS, parts=[], text="固定材料")
    trace = {}
    calls = []

    class Client:
        max_retries = 2

        def complete(self, messages, run_id, json_mode=True):
            import re
            if messages[0]["content"].startswith("## 开放标签纯文本质量评分"):
                return quality_reply(messages[-1]["content"])
            tags = re.findall(r"^- 标签：(.+)$", messages[-1]["content"], re.M)
            calls.append(tags)
            expected_hint = len(calls) > 1 and failure in ("missing", "protocol")
            assert (OPEN_SCORING_RETRY_HINT in messages[-1]["content"]) == expected_hint
            if len(calls) == 1:
                if failure == "length":
                    return LLMResponse('{"reviews":[', {}, {"finish_reason": "length"}, True)
                if failure == "protocol":
                    return LLMResponse("{}", {}, {}, True)
                if failure == "missing":
                    rows = [review(tag) for tag in tags[:16]] + [review(tags[16], relevance=0),
                                                                review("额外标签")]
                    return LLMResponse(json.dumps(dict(reviews=rows)), {}, {}, True)
                raw = dict(context={"code": "context_length_exceeded"},
                           fixed_context={"code": "fixed_context_exceeded"},
                           auth={"status_code": 401}, read={"timeout_type": "read"},
                           total={"timeout_type": "total"}).get(failure)
                if raw is None:
                    raw = {"status_code": int(failure)}
                return LLMResponse("", {}, dict(raw, retry_after=0), False)
            if failure == "missing" and len(tags) == 4:
                tags = tags[:2]
            return LLMResponse(json.dumps({"reviews": [review(t) for t in tags]}), {}, {}, True)

    found = run_sync(score(Client(), items, material, (0.3, 0.4, 0.3), "r", trace,
                           production=production))
    records = [r for r in trace["batches"] if r["step"] == "relevance"]
    assert len(trace["batches"]) <= trace["budget"]
    if failure in ("fixed_context", "auth"):
        assert len(calls) == 1 and not found
        return
    assert len(found) == 20
    if failure == "missing":
        assert records[0]["unknown"] == ["额外标签"]
        assert calls[1] == calls[0][16:]
        assert sorted(calls[2:]) == [["词18"], ["词19"]]
        assert [r["reason"] for r in records] == [
            "initial", "missing", "repeated_missing", "repeated_missing"
        ]
    elif failure in ("context", "total", "length"):
        assert sorted(calls[1:]) == sorted([calls[0][:10], calls[0][10:]])
    else:
        assert calls == [calls[0]] * 2
        assert len(records) == (2 if failure == "protocol" else 1)


@pytest.mark.parametrize("production, budget", [(True, 12), (False, 10)])
def test_persistent_omissions_exhaust_budget_in_batch_order(production, budget):
    from types import SimpleNamespace

    from tagplatform.capabilities.llm.client import LLMResponse
    from tagplatform.capabilities.llm.scheduling import run_sync
    from tagplatform.services.tags.open_scoring.recovery import score

    class Client:
        def complete(self, messages, run_id, json_mode=True):
            return LLMResponse('{"reviews":[]}', {}, {}, True)

    items = [ScoringItem(k, k, "词义", "scene", None, None, FILM_TARGET) for k in "甲乙丙丁"]
    material = SimpleNamespace(known_ids=IDS, parts=[], text="固定材料")
    trace = {}
    assert not run_sync(score(Client(), items, material, (0.3, 0.4, 0.3), "r", trace,
                              production=production))
    assert trace["budget"] == len(trace["batches"]) == budget
    singles = [r["targets"][0] for r in trace["batches"] if len(r["targets"]) == 1]
    assert singles == list("甲乙丙丁甲乙丙丁" if production else "甲乙丙丁甲乙")


def indexed_review(
    bid=1, relevance=4, semantics=4, values=(4, 3, 2), ids=("s1",), reason="见s1"
):
    row = review(relevance=relevance, semantics=semantics, values=values, ids=ids, reason=reason)
    row.pop("tag")
    row["id"] = bid
    return row


@pytest.mark.parametrize("target_id", [None, "", "  "])
def test_scene_review_requires_target_before_dispatch(content_fixture, target_id):
    from tagplatform.services.eval.open_review import ReviewRequestError, review_movie_tags

    rows = [
        dict(name="全片词", target_type="content"),
        dict(name="场景词", target_type="scene", target_id=target_id),
    ]
    with pytest.raises(ReviewRequestError, match="目标场景 ID"):
        review_movie_tags(None, content_fixture, rows, run_id="missing-target")


def test_target_validation_and_invalid_review_target_reject_fallback(content_fixture):
    from tagplatform.services.eval.open_review import ReviewRequestError, review_movie_tags

    for scope, target_id in (("invalid", "a"), ("scene", ""), ("character", "  "), ("content", None)):
        with pytest.raises(ValueError):
            Target(scope, target_id)
    with pytest.raises(ReviewRequestError, match="不支持的挂载目标类型"):
        review_movie_tags(None, content_fixture, [dict(name="词", target_type="other", target_id="x")], run_id="r")
    with pytest.raises(ReviewRequestError, match="不存在于当前影片"):
        review_movie_tags(
            None, content_fixture, [dict(name="场景词", target_type="scene", target_id="no_such_scene")], run_id="r"
        )


def test_scene_indexed_parse_and_target_evidence_validation():
    items = [
        ScoringItem("c1", "激烈打斗", "释义", "scene", "动作场面", "定义", Target("scene", "s1")),
        ScoringItem("c2", "激烈打斗", "释义", "scene", "动作场面", "定义", Target("scene", "s2")),
    ]
    raw = json.dumps(
        {
            "reviews": [
                indexed_review(1.0, ids=["s1", "s2"], reason="s1与s2均有表现"),
                indexed_review(2, ids=["s1"], reason="仅在s1中出现"),
            ]
        }
    )
    verdicts = parse_reviews(raw, items, {"s1", "s2"}, by_id=True)
    assert verdicts["c1"].score_pass is True
    assert verdicts["c1"].evidence_scene_ids == ("s1",)
    assert verdicts["c2"].score_pass is False
    assert verdicts["c2"].evidence_scene_ids == ()
    assert "s2" in verdicts["c2"].score_reason
    # 非法编号或重复编号不生效
    for bad_rows in (
        [indexed_review(True)],
        [indexed_review("1")],
        [indexed_review(0)],
        [indexed_review(1), indexed_review(1)],
    ):
        assert not parse_reviews(json.dumps({"reviews": bad_rows}), items[:1], {"s1"}, by_id=True)


def test_scene_judge_batches_by_scene_order_with_ids_and_scene_materials(content_fixture, tmp_path):
    import re
    from types import SimpleNamespace

    from tagplatform.capabilities.llm.client import LLMResponse
    from tagplatform.capabilities.prompts.open_review import (
        OPEN_SCENE_SCORING_PROMPT,
        OPEN_SCENE_SCORING_RETRY_HINT,
    )
    from tagplatform.services.content.rendering import FilmMaterial
    from tagplatform.services.generation.open.judge import judge_candidates
    from tagplatform.services.generation.open.keyframes import film_frame_parts, plan_scene_frames
    from tagplatform.services.generation.open.types import OpenCandidate

    film = content_fixture.model_copy(deep=True)
    film.content.scenes = [
        film.content.scenes[0].model_copy(update={"scene_id": f"s{i}", "description": f"描述{i}"})
        for i in (1, 2, 3, 4)
    ]
    frames = tmp_path / "frames"
    frames.mkdir()
    for sid in ("s1", "s2", "s3", "s4"):
        (frames / f"{sid}_frame_1.jpg").write_bytes(f"frame-{sid}".encode())
    parts = film_frame_parts(film, plan_scene_frames(film, tmp_path))
    material = FilmMaterial.build(film, {"script", "video"}, parts)

    spec = SimpleNamespace(run_id="r", prompt_samples=None)
    content_cands = [
        OpenCandidate("c1", "全片词", "词义", "dc", "主题", "定义", ("s1", "s2"), "理由", "stage2", "content", FILM_TARGET),
        OpenCandidate("c2", "聚类代表", "词义", "dc", "主题", "定义", ("s1",), "理由", "stage1", "content", FILM_TARGET),
    ]
    # 故意乱序输入，且 s1/s2 含同名标签「高能反转」；不涉及 s4
    scene_cands = [
        OpenCandidate("s3_a", "单场动作", "词义", "ds", "名场面", "定义", ("s3",), "理由", "stage1", "scene", Target("scene", "s3")),
        OpenCandidate("s2_a", "高能反转", "词义", "ds", "名场面", "定义", ("s2",), "理由", "stage1", "scene", Target("scene", "s2")),
        OpenCandidate("s1_a", "高能反转", "词义", "ds", "名场面", "定义", ("s1",), "理由", "stage1", "scene", Target("scene", "s1")),
    ]
    calls = []

    class SpyClient:
        def complete(self, messages, run_id, json_mode=True):
            system = messages[0]["content"]
            content = messages[-1]["content"]
            body = "\n".join(p["text"] for p in content if p["type"] == "text") if isinstance(content, list) else content
            if system.startswith("## 开放标签纯文本质量评分"):
                assert "场景：" not in body and "关键帧" not in body
                return quality_reply(body)
            frame_sids = re.findall(r"〔关键帧〕(\S+) 第 ", body)
            scenes = re.findall(r"^- 场景：([^\s（]+)", body, re.M)
            if system == OPEN_SCENE_SCORING_PROMPT:
                entries = re.findall(
                    r"^- 候选编号：(\d+)\n  - 标签：(.+)\n  - 对应场景：(\S+)",
                    body,
                    re.M,
                )
                calls.append(("scene", run_id, entries, scenes, frame_sids, OPEN_SCENE_SCORING_RETRY_HINT in body))
                # 首次请求漏判第 3 条（s3_a），触发补评并验证重新编号与材料裁剪；第 2 条故意错引 s1
                if len(entries) == 3:
                    rows = [
                        indexed_review(1, ids=["s1"], reason="s1支持"),
                        indexed_review(2, ids=["s1"], reason="只提到s1"),
                    ]
                else:
                    rows = [indexed_review(int(bid), ids=[sid], reason=f"{sid}支持") for bid, _, sid in entries]
            else:
                tags = re.findall(r"^- 标签：(.+)$", body, re.M)
                calls.append(("content", run_id, tags, scenes, frame_sids, False))
                rows = [review(tag, ids=["s1", "s2"], reason="s1与s2") for tag in tags]
            return LLMResponse(json.dumps({"reviews": rows}), {"prompt_tokens": 10, "completion_tokens": 5}, {}, True)

    audit = {}
    verdicts = judge_candidates(
        spec, SpyClient(), content_cands + scene_cands, material, (0.3, 0.4, 0.3), audit
    )
    content_call = next(c for c in calls if c[0] == "content")
    assert content_call[2] == ["全片词", "聚类代表"]
    scene_calls = [c for c in calls if c[0] == "scene"]
    # 物理隔离：全片级拿到全部 4 个场景，场景级首批按影片顺序 s1->s2->s3 且同名同批、不含 s4
    assert content_call[1] == "r:judge:1" and content_call[3] == ["s1", "s2", "s3", "s4"]
    assert len(scene_calls) == 2
    first_scene, retry_scene = scene_calls
    assert first_scene[1] == "r:judge:2"
    assert first_scene[2] == [("1", "高能反转", "s1"), ("2", "高能反转", "s2"), ("3", "单场动作", "s3")]
    assert first_scene[3] == ["s1", "s2", "s3"] and first_scene[4] == ["s1", "s2", "s3"]
    assert first_scene[5] is False
    # 漏判补评：仅剩 s3_a，重新编号为 1，仅携带 s3 材料与关键帧并带场景重试提示
    assert retry_scene[1] == "r:judge:2.retry"
    assert retry_scene[2] == [("1", "单场动作", "s3")]
    assert retry_scene[3] == ["s3"] and retry_scene[4] == ["s3"]
    assert retry_scene[5] is True
    # 判决结果：s1_a/s3_a 通过，s2_a 因借用 s1 证据被程序拒绝
    assert verdicts["c1"].score_pass is True
    assert verdicts["s1_a"].score_pass is True and verdicts["s1_a"].evidence_scene_ids == ("s1",)
    assert verdicts["s2_a"].score_pass is False and verdicts["s2_a"].evidence_scene_ids == ()
    assert verdicts["s3_a"].score_pass is True and verdicts["s3_a"].evidence_scene_ids == ("s3",)
    # 语义、价值各 2 批，相关性 content 1 批 + scene 首轮与补评 2 批，共 7 次调用
    assert audit["usage"]["calls"] == 7


def test_scene_scoring_chunks_by_batch_size_limit(content_fixture):
    import re

    from tagplatform.capabilities.llm.client import LLMResponse
    from tagplatform.capabilities.llm.scheduling import run_sync
    from tagplatform.services.content.rendering import FilmMaterial
    from tagplatform.services.tags.open_scoring.recovery import score

    film = content_fixture.model_copy(deep=True)
    film.content.scenes = [
        film.content.scenes[0].model_copy(update={"scene_id": f"s{i}", "description": f"描述{i}"})
        for i in range(1, 26)
    ]
    material = FilmMaterial.build(film, {"script"}, None)
    scene_items = [
        ScoringItem(f"id_{i}", "同名动作", "义", "scene", "动作", "定", Target("scene", f"s{i}"))
        for i in range(1, 26)
    ]
    batches_seen = []

    class Client:
        def complete(self, messages, run_id, json_mode=True):
            if messages[0]["content"].startswith("## 开放标签纯文本质量评分"):
                return quality_reply(messages[-1]["content"])
            body = messages[-1]["content"]
            entries = re.findall(r"^- 候选编号：(\d+)\n  - 标签：(.+)\n  - 对应场景：(\S+)", body, re.M)
            scenes = re.findall(r"^- 场景：([^\s（]+)", body, re.M)
            batches_seen.append((len(entries), scenes))
            rows = [indexed_review(int(bid), ids=[sid], reason=sid) for bid, _, sid in entries]
            return LLMResponse(json.dumps({"reviews": rows}), {}, {}, True)

    found = run_sync(score(Client(), scene_items, material, (0.3, 0.4, 0.3), "r", {}, production=True))
    assert len(found) == 25
    assert sorted(batches_seen) == [
        (5, [f"s{i}" for i in range(21, 26)]),
        (20, [f"s{i}" for i in range(1, 21)]),
    ]


def test_review_recovery_budgets_do_not_share_across_content_and_scene(content_fixture):
    from tagplatform.capabilities.llm.client import LLMResponse
    from tagplatform.capabilities.llm.scheduling import run_sync
    from tagplatform.services.content.rendering import FilmMaterial
    from tagplatform.services.tags.open_scoring.recovery import score

    film = content_fixture.model_copy(deep=True)
    film.content.scenes = [
        film.content.scenes[0].model_copy(update={"scene_id": f"s{i}", "description": f"描述{i}"})
        for i in (1, 2)
    ]
    material = FilmMaterial.build(film, {"script"}, None)
    content_items = [
        ScoringItem("c1", "全片1", "义", "content", None, None, FILM_TARGET),
        ScoringItem("c2", "全片2", "义", "content", None, None, FILM_TARGET),
    ]
    scene_items = [
        ScoringItem("s1", "场景1", "义", "scene", None, None, Target("scene", "s1")),
        ScoringItem("s2", "场景2", "义", "scene", None, None, Target("scene", "s2")),
    ]

    class EmptyClient:
        def complete(self, messages, run_id, json_mode=True):
            if messages[0]["content"].startswith("## 开放标签纯文本质量评分"):
                return quality_reply(messages[-1]["content"])
            return LLMResponse('{"reviews":[]}', {}, {}, True)

    trace = {}
    assert not run_sync(
        score(EmptyClient(), content_items + scene_items, material, (0.3, 0.4, 0.3), "r", trace)
    )
    # 三轮各按 content、scene 隔离，每轮 2*6，共 36
    rel_batches = [r for r in trace["batches"] if r["step"] == "relevance"]
    assert trace["budget"] == 36
    assert trace["empty_batches"] == [1, 2]
    assert sum(r["batch"] == 1 for r in rel_batches) == 6
    assert sum(r["batch"] == 2 for r in rel_batches) == 6


def _character_film(content_fixture):
    from tagplatform.schemas.content import Character

    film = content_fixture.model_copy(deep=True)
    film.asset.title = "渡口"
    film.content.characters = [
        Character(character_id="c_a", name="甲", description="船长"),
        Character(character_id="c_b", name="乙", description="新船员"),
        Character(character_id="c_c", name="丙", description="医生"),
        Character(character_id="c_no_desc", name="丁路人", description=" "),
    ]
    base = film.content.scenes[0]
    film.content.scenes = [
        base.model_copy(update={"scene_id": "S01", "description": "甲在S01", "character_ids": ["c_a", "c_no_desc"]}),
        base.model_copy(update={"scene_id": "S02", "description": "乙在S02谈及甲", "character_ids": ["c_b"]}),
        base.model_copy(update={"scene_id": "S03", "description": "乙丙在S03", "character_ids": ["c_b", "c_c"]}),
        base.model_copy(update={"scene_id": "S04", "description": "丙在S04", "character_ids": ["c_c"]}),
    ]
    return film


@pytest.mark.parametrize("total, expected_sizes", [(19, [19]), (20, [20]), (21, [20, 1])])
def test_character_scoring_batch_boundaries_and_cross_character_mixing(
    content_fixture, total, expected_sizes
):
    import re

    from tagplatform.capabilities.llm.client import LLMResponse
    from tagplatform.capabilities.llm.scheduling import run_sync
    from tagplatform.services.content.rendering import FilmMaterial
    from tagplatform.services.tags.open_scoring.recovery import score

    film = _character_film(content_fixture)
    material = FilmMaterial.build(film, {"script"}, None)
    # 故意乱序输入（丙、乙、甲），验证按角色表原序甲->乙->丙稳定排序且允许跨人合批与同人跨批
    items = [
        ScoringItem(f"b_{i}", "同名特质", "义", "character", "人物/性格", "定", Target("character", "c_b"))
        for i in range(total - 11)
    ] + [
        ScoringItem(f"a_{i}", "同名特质", "义", "character", "人物/性格", "定", Target("character", "c_a"))
        for i in range(10)
    ] + [
        ScoringItem("c_0", "同名特质", "义", "character", "人物/性格", "定", Target("character", "c_c"))
    ]
    seen_batches = []

    class Client:
        def complete(self, messages, run_id, json_mode=True):
            if messages[0]["content"].startswith("## 开放标签纯文本质量评分"):
                return quality_reply(messages[-1]["content"])
            body = messages[-1]["content"]
            entries = re.findall(
                r"^- 候选编号：(\d+)\n  - 目标角色：(.+)\n  - 标签：(.+)$", body, re.M
            )
            scenes = re.findall(r"^- 场景：([^\s（]+)", body, re.M)
            seen_batches.append((int(run_id.split(":")[2]), len(entries), scenes, entries))
            # 故意乱序返回
            rows = [
                indexed_review(int(bid), ids=scenes[:2], reason="与".join(scenes[:2]))
                for bid, _, _ in reversed(entries)
            ]
            return LLMResponse(json.dumps({"reviews": rows}), {}, {}, True)

    trace = {}
    found = run_sync(score(Client(), items, material, (0.3, 0.4, 0.3), "r", trace, production=True))
    assert len(found) == total
    seen_batches.sort(key=lambda x: x[0])
    assert [size for _, size, _, _ in seen_batches] == expected_sizes
    if total == 21:
        # 10 条甲 + 10 条乙 -> 第一批；1 条丙 -> 第二批
        assert seen_batches[0][2] == ["S01", "S02", "S03"]
        assert seen_batches[1][2] == ["S03", "S04"]


def test_character_scoring_evidence_rules_and_subbatch_recovery(content_fixture, tmp_path):
    import re
    from types import SimpleNamespace

    from tagplatform.capabilities.llm.client import LLMResponse
    from tagplatform.capabilities.prompts.open_review import (
        OPEN_CHARACTER_SCORING_PROMPT,
        OPEN_CHARACTER_SCORING_RETRY_HINT,
    )
    from tagplatform.services.content.rendering import FilmMaterial
    from tagplatform.services.generation.open.judge import judge_candidates
    from tagplatform.services.generation.open.keyframes import film_frame_parts, plan_scene_frames
    from tagplatform.services.generation.open.types import OpenCandidate

    film = _character_film(content_fixture)
    frames = tmp_path / "frames"
    frames.mkdir()
    for sid in ("S01", "S02", "S03", "S04"):
        (frames / f"{sid}_frame_1.jpg").write_bytes(f"frame-{sid}".encode())
    parts = film_frame_parts(film, plan_scene_frames(film, tmp_path))
    material = FilmMaterial.build(film, {"script", "video"}, parts)

    # 甲只出场 S01，乙出场 S02/S03；首批甲乙合批 B={S01,S02,S03}，S04 不在本批
    cands = [
        OpenCandidate("a_indirect", "重信守诺", "义", "d1", "人物/性格", "定", ("S01", "S04"), "机密理由", "character", "character", Target("character", "c_a")),
        OpenCandidate("a_dup", "重信守诺", "义", "d1", "人物/性格", "定", ("S01", "S02"), "机密理由", "character", "character", Target("character", "c_a")),
        OpenCandidate("a_out", "重信守诺", "义", "d1", "人物/性格", "定", ("S01", "S02"), "机密理由", "character", "character", Target("character", "c_a")),
        OpenCandidate("a_reason", "重信守诺", "义", "d1", "人物/性格", "定", ("S01", "S02"), "机密理由", "character", "character", Target("character", "c_a")),
        OpenCandidate("a_retry", "重信守诺", "义", "d1", "人物/性格", "定", ("S01", "S02"), "机密理由", "character", "character", Target("character", "c_a")),
        OpenCandidate("b_ok", "细致严谨", "义", "d1", "人物/性格", "定", ("S02", "S03"), "机密理由", "character", "character", Target("character", "c_b")),
    ]
    calls = []

    class SpyClient:
        def complete(self, messages, run_id, json_mode=True):
            if messages[0]["content"].startswith("## 开放标签纯文本质量评分"):
                assert "机密理由" not in messages[-1]["content"] and "S01" not in messages[-1]["content"]
                return quality_reply(messages[-1]["content"])
            assert messages[0]["content"] == OPEN_CHARACTER_SCORING_PROMPT
            content = messages[-1]["content"]
            body = "\n".join(p["text"] for p in content if p["type"] == "text") if isinstance(content, list) else content
            assert "机密理由" not in body and "丁路人" not in body and "S04" not in body
            chars = re.findall(r"^- 姓名：(.+)$", body, re.M)
            entries = re.findall(r"^- 候选编号：(\d+)\n  - 目标角色：(.+)$", body, re.M)
            scenes = re.findall(r"^- 场景：([^\s（]+)", body, re.M)
            frame_sids = re.findall(r"〔关键帧〕(\S+) 第 ", body)
            calls.append((run_id, chars, entries, scenes, frame_sids, OPEN_CHARACTER_SCORING_RETRY_HINT in body))
            if len(entries) == 6:
                # 首批故意漏判第 5 条（a_retry），其余 5 条测试所有证据边界；证据不足属于有效判决，不触发补评
                rows = [
                    indexed_review(1, ids=["S01", "S02", "S04"], reason="S01与S02支持甲"),  # 合批间接证据保留、批外 S04 排除
                    indexed_review(2, ids=["S01", "S01"], reason="仅S01"),  # 重复去重 -> 1 场不通过
                    indexed_review(3, ids=["S01", "S04"], reason="S01与S04"),  # S04 批外排除 -> 1 场不通过
                    indexed_review(4, reason="S01与S02中乙转述"),  # 理由正则提取 -> 2 场通过
                    indexed_review(6, ids=["S02", "S03"], reason="S02与S03"),  # 乙通过
                ]
            else:
                # 补评子批仅剩甲（a_retry），此时 B 缩减为仅 {S01}，即使再引 S02 也因批外被排除！
                rows = [indexed_review(1, ids=["S01", "S02"], reason="S01与S02")]
            return LLMResponse(json.dumps({"reviews": rows}), {"prompt_tokens": 10, "completion_tokens": 5}, {}, True)

    spec = SimpleNamespace(run_id="r", prompt_samples=None)
    audit = {}
    verdicts = judge_candidates(spec, SpyClient(), cands, material, (0.3, 0.4, 0.3), audit)

    assert "单一事件" not in OPEN_CHARACTER_SCORING_PROMPT
    assert "单一场景" in OPEN_CHARACTER_SCORING_PROMPT
    assert len(calls) == 2
    first, retry = calls
    assert first[1] == ["甲", "乙"]
    assert first[3] == ["S01", "S02", "S03"] and first[4] == ["S01", "S02", "S03"]
    assert first[5] is False
    # 补评只带未判项 a_retry，目标角色直接写角色名，材料和关键帧收缩到甲自己的 S01
    assert retry[0] == "r:judge:1.retry"
    assert retry[1] == ["甲"]
    assert retry[2] == [("1", "甲")]
    assert retry[3] == ["S01"] and retry[4] == ["S01"]
    assert retry[5] is True

    assert verdicts["a_indirect"].score_pass is True
    assert verdicts["a_indirect"].evidence_scene_ids == ("S01", "S02")
    assert verdicts["a_dup"].score_pass is False and verdicts["a_dup"].evidence_scene_ids == ("S01",)
    assert verdicts["a_out"].score_pass is False and verdicts["a_out"].evidence_scene_ids == ("S01",)
    assert verdicts["a_reason"].score_pass is True and verdicts["a_reason"].evidence_scene_ids == ("S01", "S02")
    assert verdicts["b_ok"].score_pass is True and verdicts["b_ok"].evidence_scene_ids == ("S02", "S03")
    # 补评子批不含乙，S02 不再可见，a_retry 有效证据只剩 S01 -> 未通过
    assert verdicts["a_retry"].score_pass is False and verdicts["a_retry"].evidence_scene_ids == ("S01",)


def test_review_recovery_budgets_isolated_across_three_scopes(content_fixture):
    from tagplatform.capabilities.llm.client import LLMResponse
    from tagplatform.capabilities.llm.scheduling import run_sync
    from tagplatform.services.content.rendering import FilmMaterial
    from tagplatform.services.tags.open_scoring.recovery import score

    film = _character_film(content_fixture)
    material = FilmMaterial.build(film, {"script"}, None)
    items = [
        ScoringItem("c1", "全片1", "义", "content", None, None, Target("content", "asset")),
        ScoringItem("s1", "场景1", "义", "scene", None, None, Target("scene", "S01")),
        ScoringItem("ch1", "角色1", "义", "character", None, None, Target("character", "c_b")),
    ]

    class EmptyClient:
        def complete(self, messages, run_id, json_mode=True):
            if messages[0]["content"].startswith("## 开放标签纯文本质量评分"):
                return quality_reply(messages[-1]["content"])
            return LLMResponse('{"reviews":[]}', {}, {}, True)

    trace = {}
    assert not run_sync(score(EmptyClient(), items, material, (0.3, 0.4, 0.3), "r", trace))
    # 三轮均按三 scope 隔离，每批 2*(1+1)=4，共 36
    rel_batches = [r for r in trace["batches"] if r["step"] == "relevance"]
    assert trace["budget"] == 36
    assert trace["empty_batches"] == [1, 2, 3]
    assert {r["scope"] for r in rel_batches} == {"content", "scene", "character"}


def test_catalog_candidate_level_matches_target_scope_except_web_derived(content_fixture):
    from types import SimpleNamespace

    from tagplatform.capabilities.llm.client import LLMResponse
    from tagplatform.services.content.rendering import FilmMaterial
    from tagplatform.services.generation.open.judge import judge_candidates
    from tagplatform.services.generation.open.types import OpenCandidate

    for source in ("stage1", "stage2", "web_generic"):
        with pytest.raises(ValueError, match="取证层级"):
            OpenCandidate("bad", "词", "义", "dc", "主题", "定", ("s1",), "", source, "scene", FILM_TARGET)
    with pytest.raises(ValueError, match="取证层级"):
        OpenCandidate("bad_c", "词", "义", "dch", "人物", "定", ("s1", "s2"), "", "character", "content", Target("character", "c1"))
    with pytest.raises(ValueError, match="取证层级非法"):
        OpenCandidate("bad_m", "梗", "义", None, "热梗", "定", (), "", "web_derived", "character", FILM_TARGET)

    film = content_fixture.model_copy(deep=True)
    film.content.scenes = [
        film.content.scenes[0].model_copy(update={"scene_id": f"s{i}", "description": f"描述{i}"})
        for i in (1, 2)
    ]
    material = FilmMaterial.build(film, {"script"}, None)
    stage1_content = OpenCandidate("c1", "全片代表", "义", "dc", "主题", "定", ("s1",), "", "stage1", "content", FILM_TARGET)
    derived_scene = OpenCandidate("m1", "场景热梗", "义", None, "热梗", "定", (), "", "web_derived", "scene", FILM_TARGET)

    class SingleSceneClient:
        def complete(self, messages, run_id, json_mode=True):
            if messages[0]["content"].startswith("## 开放标签纯文本质量评分"):
                return quality_reply(messages[-1]["content"])
            rows = [
                review("全片代表", ids=["s1"], reason="仅 s1 提及"),
                review("场景热梗", ids=["s1"], reason="s1 名场面"),
            ]
            return LLMResponse(json.dumps({"reviews": rows}), {}, {}, True)

    audit = {}
    verdicts = judge_candidates(
        SimpleNamespace(run_id="r", prompt_samples=None),
        SingleSceneClient(),
        [stage1_content, derived_scene],
        material,
        (0.3, 0.4, 0.3),
        audit,
    )
    assert verdicts["c1"].score_pass is False and "不足 2 个" in verdicts["c1"].score_reason
    assert verdicts["m1"].score_pass is True and verdicts["m1"].evidence_scene_ids == ("s1",)
    assert audit["verdicts"]["c1"]["level"] == "content"
    assert audit["verdicts"]["m1"]["level"] == "scene"


def test_three_step_judge_isolates_film_and_eliminates_low_quality_early(content_fixture):
    import re
    from types import SimpleNamespace

    from tagplatform.capabilities.llm.client import LLMResponse
    from tagplatform.services.content.rendering import FilmMaterial
    from tagplatform.services.generation.open.judge import judge_candidates
    from tagplatform.services.generation.open.types import OpenCandidate

    film = content_fixture.model_copy(deep=True)
    film.asset.title = "绝密片名"
    film.content.scenes = [
        film.content.scenes[0].model_copy(update={"scene_id": f"s{i}", "description": f"绝密剧情{i}"})
        for i in (1, 2)
    ]
    material = FilmMaterial.build(film, {"script"}, None)
    cands = [
        OpenCandidate("ok", "好标签", "清晰通用释义", "d", "主题", "定义", ("s1", "s2"), "r", "stage2", "content", FILM_TARGET),
        OpenCandidate("bad_sem", "语义差", "跑偏释义", "d", "主题", "定义", ("s1", "s2"), "r", "stage2", "content", FILM_TARGET),
        OpenCandidate("bad_val", "泛泛词", "通用释义", "d", "主题", "定义", ("s1", "s2"), "r", "stage2", "content", FILM_TARGET),
    ]
    rel_seen = []

    class ThreeStepClient:
        def complete(self, messages, run_id, json_mode=True):
            system, body = messages[0]["content"], messages[-1]["content"]
            if system.startswith("## 开放标签纯文本质量评分"):
                assert "绝密片名" not in body and "绝密剧情" not in body and "场景：" not in body
                if "仅评语义准确性" in system:
                    assert "presentation" not in system and "语义差" in body
                    rows = [
                        dict(id=i, semantics=dict(score=score, reason="语义依据"), confidence=0.7)
                        for i, score in enumerate((4, 2, 4), 1)
                    ]
                else:
                    assert "仅评标签价值" in system and "semantics" not in system
                    assert "语义差" not in body and "语义依据" not in body
                    rows = [quality_review(1, values=(4, 4, 3)), quality_review(2, values=(3, 2, 2))]
                    for row in rows:
                        del row["semantics"]
                return LLMResponse(json.dumps({"reviews": rows}), {}, {}, True)
            tags = re.findall(r"^- 标签：(.+)$", body, re.M)
            rel_seen.extend(tags)
            assert "绝密剧情1" in body
            return LLMResponse(
                json.dumps({"reviews": [dict(tag=t, relevance=dict(score=5, reason="s1与s2"), confidence=0.8) for t in tags]}),
                {},
                {},
                True,
            )

    audit = {}
    verdicts = judge_candidates(
        SimpleNamespace(run_id="r", prompt_samples=None),
        ThreeStepClient(),
        cands,
        material,
        (0.3, 0.4, 0.3),
        audit,
    )
    assert [b["step"] for b in audit["trace"]["batches"]] == ["semantics", "value", "relevance"]
    assert verdicts["ok"].confidence == 0.7
    assert verdicts["bad_sem"].value is None and not verdicts["bad_sem"].value_scores
    assert rel_seen == ["好标签"]
    assert audit["trace"]["quality_eliminated"] == ["bad_sem", "bad_val"]
    assert verdicts["ok"].score_pass is True and verdicts["ok"].relevance == 5
    assert verdicts["bad_sem"].score_pass is False and verdicts["bad_sem"].relevance is None
    assert verdicts["bad_val"].score_pass is False and verdicts["bad_val"].relevance is None


@pytest.mark.parametrize("production", [True, False])
def test_meme_quality_independent_of_evidence_scope(content_fixture, production):
    from tagplatform.capabilities.llm.client import LLMResponse
    from tagplatform.capabilities.llm.scheduling import run_sync
    from tagplatform.services.content.rendering import FilmMaterial
    from tagplatform.services.tags.open_scoring.recovery import score

    material = FilmMaterial.build(_character_film(content_fixture), {"script"}, None)
    target = FILM_TARGET if production else Target("scene", "S01")
    item = ScoringItem("m", "梗名", "梗义", "scene", "热梗", "定义", target)

    class Client:
        def complete(self, messages, run_id):
            if "影片衍生热梗" in messages[0]["content"]:
                assert "recommendation" not in messages[0]["content"]
                row = quality_review(values=(2, 5, 1))
                del row["recommendation"]
            else:
                row = dict(relevance=dict(score=5, reason="S01支撑"), confidence=0.9)
                row.update({"tag": "梗名"} if production else {"id": 1})
            return LLMResponse(json.dumps({"reviews": [row]}), {}, {}, True)

    trace = {}
    verdict = run_sync(score(Client(), [item], material, None, "r", trace, production=production))["m"]
    assert verdict.score_pass and verdict.value == 3.8
    assert verdict.value_scores == {"presentation": 2, "search": 5}
    assert [b["scope"] for b in trace["batches"]] == ["meme", "meme", target.scope]


def test_quality_step_routes_prompt_and_weights_by_scope(content_fixture):
    from tagplatform.capabilities.llm.client import LLMResponse
    from tagplatform.capabilities.llm.scheduling import run_sync
    from tagplatform.capabilities.prompts.open_review import (
        judge_text_prompt,
        OPEN_CHARACTER_SCORING_PROMPT,
        OPEN_SCENE_SCORING_PROMPT,
    )
    from tagplatform.services.content.rendering import FilmMaterial
    from tagplatform.services.tags.open_scoring.recovery import score
    from tagplatform.services.tags.value_scoring import DEFAULT_WEIGHTS_BY_SCOPE

    # 场景级与角色级相关性提示词示例须使用 scene_001 格式，避免诱导模型缩写为 S01
    assert "scene_001" in OPEN_SCENE_SCORING_PROMPT and "S01" not in OPEN_SCENE_SCORING_PROMPT
    assert "scene_001" in OPEN_CHARACTER_SCORING_PROMPT and "S01" not in OPEN_CHARACTER_SCORING_PROMPT

    film = _character_film(content_fixture)
    material = FilmMaterial.build(film, {"script"}, None)
    items = [
        ScoringItem("c1", "全片词", "通用释义", "content", "题材", "定义", Target("content", "asset")),
        ScoringItem("s1", "场景词", "通用释义", "scene", "名场面", "定义", Target("scene", "S01")),
        ScoringItem("ch1", "角色词", "通用释义", "character", "角色性格", "定义", Target("character", "c_b")),
    ]
    quality_prompts_seen = []

    class ScopeClient:
        def complete(self, messages, run_id, json_mode=True):
            system = messages[0]["content"]
            if system.startswith("## 开放标签纯文本质量评分"):
                quality_prompts_seen.append(system)
                # (pres=3, search=3, rec=1): content 加权 2.4 < 3 且单维 < 4 被淘汰，
                # scene/character 加权 3.0 >= 3 通过。
                return LLMResponse(
                    json.dumps({"reviews": [quality_review(1, semantics=4, values=(3, 3, 1))]}),
                    {},
                    {},
                    True,
                )
            if system == OPEN_SCENE_SCORING_PROMPT:
                rows = [dict(id=1, relevance=dict(score=5, reason="S01支撑"), confidence=0.9)]
            elif system == OPEN_CHARACTER_SCORING_PROMPT:
                rows = [dict(id=1, relevance=dict(score=5, reason="S02与S03支撑"), confidence=0.9)]
            else:
                rows = []
            return LLMResponse(json.dumps({"reviews": rows}), {}, {}, True)

    trace = {}
    verdicts = run_sync(
        score(ScopeClient(), items, material, DEFAULT_WEIGHTS_BY_SCOPE, "r", trace)
    )
    assert set(quality_prompts_seen) == {
        judge_text_prompt(scope, step)
        for scope in ("content", "scene", "character")
        for step in ("semantics", "value")
    }
    assert verdicts["c1"].score_pass is False and verdicts["c1"].value == 2.4
    assert verdicts["s1"].score_pass is True and verdicts["s1"].value == 3.0
    assert verdicts["ch1"].score_pass is True and verdicts["ch1"].value == 3.0


def test_review_skips_value_and_relevance_after_semantic_failure(content_fixture):
    from tagplatform.capabilities.llm.client import LLMResponse
    from tagplatform.services.eval.open_review import review_movie_tags

    class Client:
        def complete(self, messages, run_id):
            assert ":review:sem:" in run_id
            row = dict(id=1, semantics=dict(score=2, reason="释义不符"), confidence=0.9)
            return LLMResponse(json.dumps({"reviews": [row]}), {}, {}, True)

    trace = {}
    result, = review_movie_tags(
        Client(), content_fixture, [dict(name="短词", desc="释义", target_type="content")],
        run_id="r", modalities={"script"}, trace=trace,
    )
    assert result["pass"] is False and result["evaluated"]
    assert result["value"]["score"] is None and not result["value"]["dimensions"]
    assert "跳过" in result["value"]["reason"]
    assert result["relevance"]["score"] is None
    assert trace["semantics_eliminated"] == ["0"] and not trace["value_eliminated"]
