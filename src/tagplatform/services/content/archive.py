"""压缩包上传解压（内容管理页「测试自动化送测」入口，纯文件系统操作）。

职责：把上传的 zip/rar 安全解压成平台数据集布局（`data/<asset_id>/content.json`
）的目录，供编排层校验后作为新的数据集根。零 DB、不 import fastapi
（分层红线同 services/content/dataset.py）。

两条解压路径：
- **zip**：Python stdlib `zipfile`（加密包 → `RuntimeError`，转
  `ArchiveError(原因)` 由编排层映射 4xx）。中文文件名修复：Python
  zipfile 以 cp437 解非 UTF-8 名（flag bit 11 未置的 GBK 名炸成乱码），
  按 cp437 → GBK 回译；UTF-8 flag 已置的原样保留。
- **rar**：`rarfile` 库（4.x 自带纯 Python 解析器可读目录结构与
  store 条目；压缩条目需要外部后端——按 7-Zip(7z) → bsdtar(Windows
  自带 tar.exe) → unrar 顺序探测，探测序取「装了 7-Zip 的机器全量支持
  solid/加密，只有 Windows 裸机也有 store 回退」的并集）。

安全守卫（zip/rar 共用）：
- **zip-slip / 路径穿越**：每个条目的落盘目标必须仍在解压目标目录内
  （`resolve` + `relative_to` 判定），绝对路径 / `..` / 盘符穿越一律拒收
  整包（ArchiveError，而不是跳过——送测包应当整体可信，部分解压会造出
  校验时看起来合法的残缺数据集）；
- **解压总量上限**：条目数 + 解压后总字节数（zip bomb 防护），超限报错
  并清理目标目录；
- **形态过滤**：只收文件与目录条目；rar 的 symlink/hardlink（rarfile
  `issym()/islnk()`）在 Windows 数据集场景无意义且有风险，直接拒收。

产物形态（`extract_dataset_archive`）：
解压到临时目标目录后，**智能剥离至多一层包裹目录**：常见打包形态是
`<压缩包名>/data/<asset>/content.json`（解压出同名文件夹），校验布局
只需要 `data/` 起头的路径——取 `data/` 直接位于目录根；若不在根但所有
条目同属唯一一层子目录（包裹层），剥掉该层再判。返回剥离后的最终目录
（编排层拿它做布局校验与切根）。

布局校验（`validate_dataset_layout`）放本模块（纯文件系统逻辑），
协议映射（422 语义）在编排层。
"""
from __future__ import annotations

import shutil
import zipfile
from pathlib import Path

import rarfile

__all__ = [
    "ArchiveError",
    "extract_dataset_archive",
    "validate_dataset_layout",
]

#: 单包解压上限：总解压字节数（2GB；zip bomb / 误传超大包双防护）。
MAX_UNPACKED_BYTES = 2 * 1024 * 1024 * 1024

#: 资产数上限（200 部；防误传整个库、防切根后列表页爆炸）。
MAX_ASSET_COUNT = 200

#: rarfile 外部解压后端探测序：7-Zip（全量支持 solid/加密）→
#: Windows 自带 bsdtar（store 回退）→ unrar。rarfile 自身按
#: unrar → unar → 7z → 7zz → bsdtar 顺序找，但默认可执行名是 unix 形态
#: （7z 需在 PATH；Windows 自带的是 tar.exe 不是 bsdtar）——这里显式
#: 依次指认，找到第一个能 `--version`/`i` 探活通过的为止。
_RAR_BACKEND_CANDIDATES = (
    r"C:\Program Files\7-Zip\7z.exe",
    r"C:\Program Files (x86)\7-Zip\7z.exe",
    "7z",
    r"C:\Windows\System32\tar.exe",
    "bsdtar",
    "unrar",
)


class ArchiveError(Exception):
    """压缩包不可解/不合规（原因文案直接透出给前端弹窗）。"""

    def __init__(self, reason: str):
        super().__init__(reason)
        self.reason = reason


# ---------- rar 后端 ----------

_rar_backend_ready = False


def _setup_rar_backend() -> None:
    r"""为 rarfile 指认可用的外部解压工具（进程内只探一次）。

    rarfile 默认按 unix 可执行名找 unrar/7z/bsdtar，Windows 裸机全
    探不到；7-Zip 默认装 `C:\Program Files\7-Zip\7z.exe`（不在 PATH），
    Windows 自带的是 `tar.exe`。逐候选 subprocess 探活（`--version`
    或 `i`），把第一个通过的写进 rarfile 的工具变量。探完全不通过也
    不抛——纯 Python 解析器还能读 store 条目，真正缺后端会等到读
    压缩条目时抛 RarCannotExec，本模块就地转 ArchiveError。
    """
    global _rar_backend_ready
    if _rar_backend_ready:
        return
    for candidate in _RAR_BACKEND_CANDIDATES:
        exe = shutil.which(candidate) if not Path(candidate).exists() else candidate
        if not exe:
            continue
        tool, ok = _probe_rar_tool(exe)
        if ok:
            if tool == "7z":
                rarfile.SEVENZIP_TOOL = exe
                rarfile.UNRAR_TOOL = exe
            elif tool == "bsdtar":
                rarfile.BSDTAR_TOOL = exe
            elif tool == "unrar":
                rarfile.UNRAR_TOOL = exe
            _rar_backend_ready = True
            return
    _rar_backend_ready = True


def _probe_rar_tool(exe: str) -> tuple[str, bool]:
    """探活一个候选后端：7z/bsdtar/unrar 各自的版本探针。"""
    import subprocess

    probes = {
        "7z": [exe, "i", "-bso0", "-bsp0"],
        "bsdtar": [exe, "--version"],
        "unrar": [exe, "-?"],
    }
    for tool, cmd in probes.items():
        try:
            proc = subprocess.run(
                cmd, capture_output=True, timeout=10,
                creationflags=subprocess.CREATE_NO_WINDOW)
        except (OSError, subprocess.TimeoutExpired):
            continue
        if proc.returncode == 0:
            return tool, True
    return "", False


# ---------- 通用守卫 ----------

def _safe_target(dest_root: Path, member_path: str) -> Path:
    """条目落盘目标守卫：穿越/绝对路径一律拒收整包。

    normalize（resolve）后必须仍在 dest_root 内——`../x`、盘符绝对
    路径、Windows 保留设备名形态全部越界，抛 ArchiveError。
    """
    root_resolved = dest_root.resolve()
    target = (dest_root / member_path).resolve()
    try:
        target.relative_to(root_resolved)
    except ValueError:
        raise ArchiveError(
            f"压缩包内含不安全路径（疑似路径穿越）：{member_path}") from None
    return target


def _check_budget(total_bytes: int, file_size: int) -> int:
    """解压总字节数预算：超 2GB 拒收（zip bomb 防护）。"""
    total_bytes += file_size
    if total_bytes > MAX_UNPACKED_BYTES:
        raise ArchiveError(
            f"解压后总大小超过上限 {MAX_UNPACKED_BYTES // (1024**3)}GB")
    return total_bytes


# ---------- zip ----------

def _fix_zip_name(info: zipfile.ZipInfo) -> str:
    """修复 zip 中文文件名：cp437 误码 → GBK 回译。

    Python zipfile 对 UTF-8 flag（bit 11）未置的名字按 cp437 解码；
    Windows 资源管理器/WinRAR 打的中文包名字是 GBK 字节。判据：flag
    未置且原始字节能按 cp437 编回、按 GBK 解出合法 UTF-8 字符串——就
    用 GBK 名；否则原样（UTF-8 flag 已置的名字 zipfile 已解对）。
    """
    if info.flag_bits & 0x800:
        return info.filename
    raw = info.filename.encode("cp437", errors="strict")
    try:
        return raw.decode("gbk")
    except (UnicodeDecodeError, UnicodeEncodeError):
        return info.filename


def _extract_zip(archive_path: Path, dest_root: Path) -> None:
    """stdlib zipfile 解压（加密 → ArchiveError；逐条目穿越守卫）。"""
    try:
        with zipfile.ZipFile(archive_path) as zf:
            members = zf.infolist()
            total_bytes = 0
            for info in members:
                name = _fix_zip_name(info)
                if info.is_dir():
                    _safe_target(dest_root, name).mkdir(parents=True, exist_ok=True)
                    continue
                target = _safe_target(dest_root, name)
                total_bytes = _check_budget(total_bytes, info.file_size)
                target.parent.mkdir(parents=True, exist_ok=True)
                try:
                    with zf.open(info) as src, open(target, "wb") as out:
                        shutil.copyfileobj(src, out)
                except RuntimeError as exc:
                    # zipfile 加密包未提供密码 → RuntimeError
                    raise ArchiveError(
                        "zip 包已加密，暂不支持加密压缩包上传") from exc
                except zipfile.BadZipFile as exc:
                    raise ArchiveError(f"zip 包损坏或格式非法：{exc}") from exc
    except zipfile.BadZipFile as exc:
        raise ArchiveError(f"zip 包损坏或格式非法：{exc}") from exc


# ---------- rar ----------

def _extract_rar(archive_path: Path, dest_root: Path) -> None:
    """rarfile 解压（solid/压缩条目依赖外部后端；缺失 → ArchiveError
    带安装指引）。"""
    _setup_rar_backend()
    try:
        rf = rarfile.RarFile(str(archive_path))
        if rf.needs_password():
            raise ArchiveError("rar 包已加密，暂不支持加密压缩包上传")
        total_bytes = 0
        for info in rf.infolist():
            if info.is_symlink():
                raise ArchiveError(
                    f"rar 包内含链接条目（{info.filename}），不支持上传")
            if info.isdir():
                _safe_target(dest_root, info.filename).mkdir(
                    parents=True, exist_ok=True)
                continue
            name = info.filename
            target = _safe_target(dest_root, name)
            total_bytes = _check_budget(total_bytes, info.file_size)
            target.parent.mkdir(parents=True, exist_ok=True)
            try:
                with rf.open(info) as src, open(target, "wb") as out:
                    shutil.copyfileobj(src, out)
            except rarfile.RarCannotExec as exc:
                raise ArchiveError(
                    "本机缺少 RAR 解压工具（7-Zip/unrar），无法解压该 rar 包"
                    "（solid 固实包或压缩条目需要外部工具）；请安装 7-Zip "
                    "或改用 zip 上传") from exc
            except rarfile.RarWrongPassword as exc:
                raise ArchiveError("rar 包密码错误") from exc
            except rarfile.Error as exc:
                raise ArchiveError(f"rar 包损坏或格式非法：{exc}") from exc
    except ArchiveError:
        raise
    except rarfile.Error as exc:
        raise ArchiveError(f"rar 包损坏或格式非法：{exc}") from exc


# ---------- 布局剥离与校验 ----------

def _strip_wrapper_dir(dest_root: Path) -> Path:
    """剥离至多一层包裹目录：`<压缩包名>/data/...` → 返回含 data/ 的层。

    判据：dest_root 下没有 data/ 目录、且只有一个子目录、且该子目录
    下有 data/（或再无其他内容可继续剥）——逐层下钻（最多两层，防
    `a/b/data/` 深嵌套常见形态误收）。找不到 data/ 就原样返回（由
    validate_dataset_layout 报具体缺什么）。
    """
    current = dest_root
    for _ in range(2):
        if (current / "data").is_dir():
            return current
        children = [p for p in current.iterdir() if p.name != "__MACOSX"]
        if len(children) == 1 and children[0].is_dir():
            current = children[0]
            continue
        break
    return current


def validate_dataset_layout(root: Path) -> list[str]:
    """校验数据集布局：`data/<asset_id>/content.json`，返回合规 asset_id 清单。

    规则：`data/` 下每个一级子目录即资产目录，内必须有可解析的
    content.json（能被 load_dataset_content 读成 ContentJSON 才算——
    「能列出文件」不等于「布局合规」）；空 data/、无 data/、零可加载
    资产都抛 ArchiveError（带原因），>200 部超限报错。
    """
    from tagplatform.services.content.dataset import load_dataset_content

    data_dir = root / "data"
    if not data_dir.is_dir():
        raise ArchiveError(
            "压缩包解压后未找到 data/ 目录（要求布局：data/<影片名>/content.json）")
    asset_ids: list[str] = []
    for asset_dir in sorted(data_dir.iterdir()):
        if not asset_dir.is_dir():
            continue
        content_file = asset_dir / "content.json"
        if not content_file.is_file():
            continue
        try:
            load_dataset_content(content_file)
        except Exception:
            continue
        asset_ids.append(asset_dir.name)
    if not asset_ids:
        raise ArchiveError(
            "data/ 目录下未发现任何可加载资产（需 data/<影片名>/content.json，"
            "且 content.json 可解析）")
    if len(asset_ids) > MAX_ASSET_COUNT:
        raise ArchiveError(
            f"资产数 {len(asset_ids)} 超过上限 {MAX_ASSET_COUNT} 部")
    return asset_ids


# ---------- 入口 ----------

def extract_dataset_archive(
    archive_path: Path,
    dest_root: Path,
) -> tuple[Path, list[str]]:
    """解压 zip/rar 到 dest_root，校验数据集布局，返回 (最终根, asset_ids)。

    调用方（编排层）负责 dest_root 的唯一性与清理；本函数只保证：
    失败时把已解压的残骸清干净（失败零残留）。包裹目录剥离发生在
    校验前——`<压缩包名>/data/` 形态剥到含 data/ 的那层。
    """
    suffix = archive_path.suffix.lower()
    try:
        if suffix == ".zip":
            _extract_zip(archive_path, dest_root)
        elif suffix == ".rar":
            _extract_rar(archive_path, dest_root)
        else:
            raise ArchiveError(
                f"不支持的压缩包格式：{suffix or '（无后缀）'}（支持 zip / rar）")
        final_root = _strip_wrapper_dir(dest_root)
        asset_ids = validate_dataset_layout(final_root)
        return final_root, asset_ids
    except Exception:
        shutil.rmtree(dest_root, ignore_errors=True)
        raise
