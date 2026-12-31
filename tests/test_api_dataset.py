"""数据集浏览 API 测试（数据层重构 Task 8）。

内容管理从「DB 资产登记（上传/导入 → media_asset）」切换为「数据集目录
只读浏览」。契约（brief Interfaces）：

- `POST /api/v1/dataset/root`（body `{root}`，进程内 override + 重启回落
  .env 默认，机制同评测 dataset-root）：有效根 → `{root, is_default:
  False}`，幂等；空串 → 422（形状）；坏根（不存在 / 非目录 / 零可加载
  资产）→ 422 带原因，失败不变更生效值；重启回落由 `is_default` 表达；
- `GET /api/v1/dataset/root`：默认态 = settings 根 + `is_default: True`；
- `GET /api/v1/dataset/assets`：`list[{asset_id, title}]`（迷你数据集两
  资产；空目录/坏 JSON 目录跳过——list = 可加载集合）；缺根 → `[]`；
- `GET /api/v1/dataset/assets/{asset_id}`：ContentJSON（speak_id→
  speaker_id 改名契约在序列化结果里可断言）；无 content.json 的资产/
  未知资产 → 404；
- **路径穿越守卫**：asset_id 形态校验（白名单 `^[A-Za-z0-9_-]{1,64}$`，
  同评测 `_TT_FILENAME_RE` 做法）——`../`、绝对路径、点串全部按 404
  处理；圈外蜜罐 content.json 证明守卫真的挡住了穿越（无守卫时
  `../../secret` 会读到圈外文件返回 200）；
- 权限：POST root 仅 admin（reviewer 403）；GET 端点登录即可。
"""

from __future__ import annotations

from pathlib import Path

import pytest

from tests.users_fixture import become_reviewer

# 与 test_dataset_reader 同款上游模板：台词字段用 speak_id（远端数据集
# 笔误，读入口统一改名 speaker_id）——detail 端点断言改名契约
_UPSTREAM_TEMPLATE = """{{
  "schema_version": "1.0",
  "asset": {{"asset_id": "{tt}", "asset_type": "movie", "title": "{title}"}},
  "content": {{
    "description": "一部测试影片的整体剧情描述。",
    "characters": [{{"character_id": "character_001", "name": "主角"}}],
    "scenes": [
      {{
        "scene_id": "scene_001", "start_ms": 0, "end_ms": 60000,
        "description": "开场对话。",
        "dialogues": [
          {{"dialogue_id": "d1", "speak_id": "character_001", "text": "你好。",
             "start_ms": 1000, "end_ms": 2000}}
        ]
      }}
    ]
  }}
}}
"""


def _write_mini_dataset(root: Path) -> None:
    """迷你数据集：两个正常 tt 目录 + 一个空目录 + 一个坏 JSON 目录。"""
    data = root / "data"
    for tt, title in (("tt0000001", "A Movie"), ("tt0000002", "B Movie")):
        movie_dir = data / tt
        movie_dir.mkdir(parents=True, exist_ok=True)
        (movie_dir / "content.json").write_text(
            _UPSTREAM_TEMPLATE.format(tt=tt, title=title), encoding="utf-8")
    (data / "tt_empty").mkdir()  # 空目录：没有 content.json
    bad = data / "tt_bad"
    bad.mkdir()
    (bad / "content.json").write_text('{"schema_version": 截断的坏 JSON',
                                       encoding="utf-8")


def _set_root(client, root: Path):
    """把浏览根切到迷你数据集（有效根 → 200）。"""
    resp = client.post("/api/v1/dataset/root", json={"root": str(root)})
    assert resp.status_code == 200, resp.text


# ---------------------------------------------------------------- root 端点


def test_root_default_then_switch(client, tmp_path):
    """默认态 = settings 根 + is_default；POST 切根 → 读路径跟随；幂等。"""
    # client fixture：dataset_root 指向 tmp 下不存在的空目录（隔离）
    resp = client.get("/api/v1/dataset/root")
    assert resp.status_code == 200
    assert resp.json() == {
        "root": str(client.app.state.settings.dataset_root),
        "is_default": True,
    }

    root = tmp_path / "ds"
    _write_mini_dataset(root)
    resp = client.post("/api/v1/dataset/root", json={"root": str(root)})
    assert resp.status_code == 200, resp.text
    assert resp.json() == {"root": str(root), "is_default": False}
    # 读路径跟随新根
    assert client.get("/api/v1/dataset/root").json() == {
        "root": str(root), "is_default": False}
    # 二次 POST 相同根 → 200 幂等
    assert client.post("/api/v1/dataset/root",
                       json={"root": str(root)}).status_code == 200


def test_set_root_bad_roots_422(client, tmp_path):
    """空串 422（形状）；不存在/非目录/零可加载资产 → 422 带原因，失败不变更。"""
    root = tmp_path / "ds"
    _write_mini_dataset(root)
    _set_root(client, root)

    # 空字符串 → 422 形状拒绝
    assert client.post("/api/v1/dataset/root",
                       json={"root": ""}).status_code == 422
    # 不存在路径 → 422 带原因
    resp = client.post("/api/v1/dataset/root",
                       json={"root": str(tmp_path / "nope")})
    assert resp.status_code == 422
    assert "不存在" in resp.json()["detail"]
    # 文件（非目录）→ 422
    a_file = tmp_path / "plain.txt"
    a_file.write_text("x", encoding="utf-8")
    assert client.post("/api/v1/dataset/root",
                       json={"root": str(a_file)}).status_code == 422
    # 目录存在但零可加载资产 → 422 带原因
    empty = tmp_path / "empty-dir"
    empty.mkdir()
    resp = client.post("/api/v1/dataset/root", json={"root": str(empty)})
    assert resp.status_code == 422
    assert "资产" in resp.json()["detail"]
    # 失败的 POST 不变更生效值
    assert client.get("/api/v1/dataset/root").json() == {
        "root": str(root), "is_default": False}


# ---------------------------------------------------------------- 资产清单


def test_list_assets_two_movies_skips_empty_and_bad(client, tmp_path):
    """list = 可加载集合：空目录/坏 JSON 目录不进列表；结果按 asset_id 排序。"""
    root = tmp_path / "ds"
    _write_mini_dataset(root)
    _set_root(client, root)
    resp = client.get("/api/v1/dataset/assets")
    assert resp.status_code == 200
    assert resp.json() == [
        {
            "asset_id": "tt0000001",
            "title": "A Movie",
            "duration_ms": 60000,
            "character_count": 1,
            "scene_count": 1,
        },
        {
            "asset_id": "tt0000002",
            "title": "B Movie",
            "duration_ms": 60000,
            "character_count": 1,
            "scene_count": 1,
        },
    ]


def test_list_assets_missing_root_returns_empty(client):
    """默认根（client fixture 指向不存在的目录）→ 空列表不抛异常。"""
    resp = client.get("/api/v1/dataset/assets")
    assert resp.status_code == 200
    assert resp.json() == []


# ---------------------------------------------------------------- 资产详情


def test_asset_detail_returns_content_json(client, tmp_path):
    """详情回 ContentJSON：asset 块 + speak_id→speaker_id 改名契约可断言。"""
    root = tmp_path / "ds"
    _write_mini_dataset(root)
    _set_root(client, root)
    resp = client.get("/api/v1/dataset/assets/tt0000001")
    assert resp.status_code == 200, resp.text
    body = resp.json()
    assert body["asset"]["asset_id"] == "tt0000001"
    assert body["asset"]["title"] == "A Movie"
    assert body["content"]["summary"] == "一部测试影片的整体剧情描述。"
    dialogue = body["content"]["scenes"][0]["dialogues"][0]
    # 改名后按角色表反查真名：说话人不得退化成「未知」或裸 id
    assert dialogue["speaker_id"] == "character_001"
    assert dialogue["speaker_name"] == "主角"
    assert dialogue["speaker"] == "主角"


def test_asset_detail_404_missing_and_unknown(client, tmp_path):
    """无 content.json 的资产（tt_empty）/坏 JSON（tt_bad）/未知 → 404。"""
    root = tmp_path / "ds"
    _write_mini_dataset(root)
    _set_root(client, root)
    assert client.get(
        "/api/v1/dataset/assets/tt_empty").status_code == 404
    assert client.get(
        "/api/v1/dataset/assets/tt_bad").status_code == 404
    assert client.get(
        "/api/v1/dataset/assets/tt9999").status_code == 404


# ---------------------------------------------------------------- 场景关键帧


def test_scene_keyframe_returns_middle_frame(client, tmp_path):
    root = tmp_path / "ds"
    _write_mini_dataset(root)
    _set_root(client, root)
    frames = Path(root) / "data" / "tt0000001" / "frames"
    frames.mkdir(parents=True)
    (frames / "scene_001_1.jpg").write_bytes(b"one")
    (frames / "scene_001_2.jpg").write_bytes(b"two")
    (frames / "scene_001_3.jpg").write_bytes(b"three")

    resp = client.get(
        "/api/v1/dataset/assets/tt0000001/scenes/scene_001/keyframe")
    assert resp.status_code == 200
    assert resp.content == b"two"
    assert resp.headers["content-type"].startswith("image/")


def test_scene_keyframe_missing_and_invalid(client, tmp_path):
    root = tmp_path / "ds"
    _write_mini_dataset(root)
    _set_root(client, root)
    assert client.get(
        "/api/v1/dataset/assets/tt0000001/scenes/scene_999/keyframe"
    ).status_code == 404
    assert client.get(
        "/api/v1/dataset/assets/..%2F..%2Fetc/scenes/scene_001/keyframe"
    ).status_code == 404


# ---------------------------------------------------------------- 穿越守卫


def test_asset_detail_path_traversal_404(client, tmp_path):
    """穿越 asset_id（../、绝对路径、点串、空串、超长）一律 404。

    蜜罐反证：数据集根之外的 tmp_path/secret/content.json，裸
    `DatasetReader.load("../../secret")` 无守卫时真能读到它（穿越真实可达，
    非「碰巧 404」）——编排层守卫（`^[A-Za-z0-9_-]{1,64}$`）把它拦成 404。
    守卫用直接调用断言（raw `../` 会被 httpx2 客户端规范化掉到不了服务端，
    编码形态经 HTTP 层另测）。
    """
    from fastapi import HTTPException

    from tagplatform.orchestration.content import get_asset as get_asset_usecase
    from tagplatform.services.content.dataset import DatasetReader

    root = tmp_path / "ds"
    _write_mini_dataset(root)
    _set_root(client, root)
    canary = tmp_path / "secret"
    canary.mkdir()
    (canary / "content.json").write_text(
        _UPSTREAM_TEMPLATE.format(tt="tt_secret", title="Secret Movie"),
        encoding="utf-8")

    # 反证：守卫不在时穿越路径真实可达（圈外蜜罐可读）
    assert DatasetReader(root).load(
        "../../secret").asset.title == "Secret Movie"

    state = client.app.state.dataset_root_state
    for bad in ("", "..", ".", "....", "../tt0000001", "../../secret",
                "/etc/passwd", "tt0000001/../tt0000002", "a.b", "a b",
                "a\\b", "a:b", "%2e%2e"):
        with pytest.raises(HTTPException) as exc_info:
            get_asset_usecase(state, bad)
        assert exc_info.value.status_code == 404, f"{bad!r} 未被守卫拦截"

    # HTTP 层：能到达服务端的编码/点串形态 → 404（守卫或路由兜底）
    for bad in ("..%2F..%2Fsecret", "%2e%2e%2fsecret", "tt0000001%00",
                "a.b", "a%2Fb"):
        resp = client.get(f"/api/v1/dataset/assets/{bad}")
        assert resp.status_code == 404, f"{bad!r} → {resp.status_code}"
    # 蜜罐本体不在数据集内：正常 id 形态也读不到（data/ 下无此目录）
    assert client.get(
        "/api/v1/dataset/assets/tt_secret").status_code == 404


def test_asset_detail_overlong_asset_id_404(client, tmp_path):
    """超长 asset_id（> 64，同 _TT_FILENAME_RE 长度上限）→ 404。"""
    root = tmp_path / "ds"
    _write_mini_dataset(root)
    _set_root(client, root)
    resp = client.get("/api/v1/dataset/assets/" + "a" * 65)
    assert resp.status_code == 404


# ---------------------------------------------------------------- 权限


def test_set_root_admin_only_gets_login_level(client, tmp_path):
    """POST root 仅 admin（reviewer 403）；GET 端点 reviewer 可读。"""
    root = tmp_path / "ds"
    _write_mini_dataset(root)
    become_reviewer(client)

    assert client.post(
        "/api/v1/dataset/root", json={"root": str(root)}).status_code == 403
    # 读端点登录即可
    assert client.get("/api/v1/dataset/root").status_code == 200
    assert client.get("/api/v1/dataset/assets").status_code == 200
    assert client.get(
        "/api/v1/dataset/assets/tt9999").status_code == 404


def test_requires_login_401(client):
    """未登录：全部端点 401（create_app include 时统一挂会话保护）。"""
    from fastapi.testclient import TestClient

    anon = TestClient(client.app)  # 不进 lifespan、不登录
    assert anon.get("/api/v1/dataset/root").status_code == 401


# ---------------------------------------------------------------- 压缩包上传


def _make_zip(path: Path, files: dict[str, str]) -> Path:
    """造测试 zip：{压缩包内路径: 文本内容}。"""
    import zipfile

    with zipfile.ZipFile(path, "w") as zf:
        for name, content in files.items():
            zf.writestr(name, content)
    return path


def _movie_content(tt: str, title: str) -> str:
    return _UPSTREAM_TEMPLATE.format(tt=tt, title=title)


def _upload(client, archive_path: Path, name: str | None = None):
    """POST /dataset/upload 的 multipart 包装。"""
    with open(archive_path, "rb") as f:
        return client.post(
            "/api/v1/dataset/upload",
            files={"archive": (name or archive_path.name, f)},
        )


def test_upload_zip_valid_switches_root(client, tmp_path):
    """合规 zip（根下直接 data/）→ 200；根自动切到产物目录；资产可列出。"""
    zip_path = _make_zip(tmp_path / "batch.zip", {
        "data/tt0000001/content.json": _movie_content("tt0000001", "A Movie"),
        "data/tt0000002/content.json": _movie_content("tt0000002", "B Movie"),
    })
    resp = _upload(client, zip_path)
    assert resp.status_code == 200, resp.text
    body = resp.json()
    assert body["asset_ids"] == ["tt0000001", "tt0000002"]
    assert body["root"] == body["dataset_root"]

    # 根已自动切换（is_default=false），读路径即时跟随
    root_resp = client.get("/api/v1/dataset/root")
    assert root_resp.json() == {"root": body["root"], "is_default": False}
    ids = [a["asset_id"] for a in client.get("/api/v1/dataset/assets").json()]
    assert ids == ["tt0000001", "tt0000002"]


def test_upload_zip_wrapper_dir_stripped(client, tmp_path):
    """一层包裹目录（<压缩包名>/data/）→ 智能剥离后正常切根。"""
    zip_path = _make_zip(tmp_path / "wrapped.zip", {
        "batch-root/data/tt0000001/content.json":
            _movie_content("tt0000001", "A Movie"),
    })
    resp = _upload(client, zip_path)
    assert resp.status_code == 200, resp.text
    assert resp.json()["asset_ids"] == ["tt0000001"]
    # 返回的 root 是含 data/ 的那一层（包裹层 batch-root 已剥掉）
    assert resp.json()["root"].endswith("batch-root")


def test_upload_rejects_bad_extension_422(client, tmp_path):
    """非 zip/rar 后缀（.7z / 无后缀 / .tar.gz）→ 422。"""
    from io import BytesIO

    for name in ("batch.7z", "noext", "batch.tar.gz"):
        resp = client.post("/api/v1/dataset/upload",
                           files={"archive": (name, BytesIO(b"x"))})
        assert resp.status_code == 422, name
        assert "不支持的压缩包格式" in resp.json()["detail"]


def test_upload_no_data_dir_422(client, tmp_path):
    """zip 里没有 data/ 目录 → 422 带原因，不切根，无残骸。"""
    zip_path = _make_zip(tmp_path / "nodata.zip", {
        "movies/tt0000001/content.json": _movie_content("tt0000001", "A Movie"),
    })
    before = client.get("/api/v1/dataset/root").json()
    resp = _upload(client, zip_path)
    assert resp.status_code == 422
    assert "data/" in resp.json()["detail"]
    # 失败零副作用：根不变更，uploads 目录无残骸
    assert client.get("/api/v1/dataset/root").json() == before
    uploads = Path(client.app.state.settings.output_root) / "uploads"
    assert not uploads.exists() or not any(uploads.iterdir())


def test_upload_empty_data_no_loadable_assets_422(client, tmp_path):
    """data/ 存在但零可加载资产（无 content.json / 全坏 JSON）→ 422。"""
    zip_path = _make_zip(tmp_path / "empty.zip", {
        "data/tt_empty/keep.txt": "不是 content.json",
        "data/tt_bad/content.json": '{"schema_version": 截断的坏 JSON',
    })
    resp = _upload(client, zip_path)
    assert resp.status_code == 422
    assert "可加载资产" in resp.json()["detail"]


def test_upload_zip_slip_rejected_422(client, tmp_path):
    """zip-slip 条目（../evil.txt）→ 422 拒收整包，解压目标无越界文件。"""
    import zipfile

    zip_path = tmp_path / "evil.zip"
    with zipfile.ZipFile(zip_path, "w") as zf:
        zf.writestr("data/tt0000001/content.json",
                    _movie_content("tt0000001", "A Movie"))
        zf.writestr("../evil.txt", "越界内容")
    resp = _upload(client, zip_path)
    assert resp.status_code == 422
    assert "不安全路径" in resp.json()["detail"]
    # 蜜罐：解压根之外的 tmp 层未被写入
    assert not (tmp_path / "evil.txt").exists()


def test_upload_rar_valid(client, tmp_path):
    """合规 rar（RAR5 store 条目）→ 200 切根，走 rarfile 纯 Python 路径。

    样本为手工构造的最小 RAR5（store 未压缩条目）：rarfile 4.x 的纯
    Python 解析器无需外部工具即可列目录 + 读内容，故本用例在无 7z/
    unrar 后端的裸机 CI 上也能回归（压缩/solid 条目才需要外部后端）。
    """
    rar = _make_rar5(tmp_path / "batch.rar", {
        "data/tt0000001/content.json": _movie_content("tt0000001", "A Movie"),
        "data/tt0000002/content.json": _movie_content("tt0000002", "B Movie"),
    })
    resp = _upload(client, rar)
    assert resp.status_code == 200, resp.text
    body = resp.json()
    assert body["asset_ids"] == ["tt0000001", "tt0000002"]
    assert body["root"] == body["dataset_root"]
    ids = [a["asset_id"] for a in client.get("/api/v1/dataset/assets").json()]
    assert ids == ["tt0000001", "tt0000002"]


def _rar5_vint(n: int) -> bytes:
    """RAR5 vint 编码（7bit 一段，高位续传标记）。"""
    out = bytearray()
    while True:
        b = n & 0x7F
        n >>= 7
        if n:
            out.append(b | 0x80)
        else:
            out.append(b)
            return bytes(out)


def _rar5_block(block_type: int, payload: bytes,
                data: bytes | None = None) -> bytes:
    """RAR5 块：CRC32 + vint(hdrlen) + type + flags + [vint(datalen)] + payload。

    CRC 覆盖 vint(hdrlen) 起的整个头（即 rarfile 校验的 hdata[4:]）。
    """
    import struct
    import zlib

    flags = 0x0002 if data is not None else 0x0000  # 0x02 = data area
    body = _rar5_vint(block_type) + _rar5_vint(flags)
    if data is not None:
        body += _rar5_vint(len(data))
    body += payload
    hdata = _rar5_vint(len(body)) + body
    crc = zlib.crc32(hdata) & 0xFFFFFFFF
    return struct.pack("<I", crc) + hdata + (data or b"")


def _rar5_file_block(name: str, content: bytes) -> bytes:
    """RAR5 文件块（store 条目：file_flags 带 CRC32，无 mtime/unix 权限）。"""
    import struct
    import zlib

    payload = (_rar5_vint(0x0004)  # file_flags: HAS_CRC32
               + _rar5_vint(len(content))  # file_size（未压缩）
               + _rar5_vint(0x20)  # mode = 0x20（普通文件）
               + struct.pack("<I", zlib.crc32(content) & 0xFFFFFFFF)
               + _rar5_vint(0)  # compression flags = store
               + _rar5_vint(0)  # host os = Windows
               + _rar5_vint(len(name.encode("utf-8")))
               + name.encode("utf-8"))
    return _rar5_block(2, payload, data=content)  # type 2 = file


def _make_rar5(path: Path, files: dict[str, str]) -> Path:
    """手工构造最小 RAR5 store 压缩包（{压缩包内路径: 文本内容}）。

    结构：签名 + main header（payload=vint(main_flags=0)）+ 文件块们。
    RAR5 格式没有公开的压缩算法规范，但 store（未压缩）条目只涉及
    块结构与 CRC——可完整自造，测试不依赖外部样本或本机解压工具。
    """
    out = b"\x52\x61\x72\x21\x1a\x07\x01\x00"  # RAR5 签名
    out += _rar5_block(1, _rar5_vint(0))  # type 1 = main header
    for name, text in files.items():
        out += _rar5_file_block(name, text.encode("utf-8"))
    path.write_bytes(out)
    return path


def test_upload_admin_only_403(client, tmp_path):
    """非 admin 上传 → 403。"""
    zip_path = _make_zip(tmp_path / "batch.zip", {
        "data/tt0000001/content.json": _movie_content("tt0000001", "A Movie"),
    })
    become_reviewer(client)
    resp = _upload(client, zip_path)
    assert resp.status_code == 403


def test_upload_requires_login_401(client, tmp_path):
    """未登录上传 → 401。"""
    from fastapi.testclient import TestClient

    zip_path = _make_zip(tmp_path / "batch.zip", {
        "data/tt0000001/content.json": _movie_content("tt0000001", "A Movie"),
    })
    anon = TestClient(client.app)
    with open(zip_path, "rb") as f:
        resp = anon.post("/api/v1/dataset/upload",
                         files={"archive": ("batch.zip", f)})
    assert resp.status_code == 401
    assert anon.get("/api/v1/dataset/assets").status_code == 401
    assert anon.get(
        "/api/v1/dataset/assets/tt0000001").status_code == 401
    assert anon.post(
        "/api/v1/dataset/root", json={"root": "/tmp"}).status_code == 401
