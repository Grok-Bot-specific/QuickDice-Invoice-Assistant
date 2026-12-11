"""运行环境（runtime\\python）：找、下载、校验、解压。不依赖 Qt，启动器 exe 里也能用。

套件根目录的布局：
    <套件根>\\runtime.json            运行包的下载地址、大小、SHA256（随源码发布）
    <套件根>\\runtime\\python\\         解压后的运行环境（python.exe + 全部依赖），不进仓库
    <套件根>\\runtime\\<包名>.zip.part  下载中的临时文件，断网后再点会接着下

运行包是一个 zip，顶层就是 python\\ 文件夹。解压先放 python.partial\\，全部写完再改名成 python\\，
中途断电或出错不会留下半套环境。
"""

from __future__ import annotations

import hashlib
import json
import os
import shutil
import threading
import urllib.request
import zipfile
from dataclasses import dataclass
from pathlib import Path
from typing import Callable

MANIFEST = "runtime.json"
RUNTIME_DIR = "runtime"
PYTHON_DIR = "python"
CHUNK = 256 * 1024
USER_AGENT = "QuickDice-Launcher"

# progress(阶段, 已完成字节, 总字节)；阶段：download / verify / extract
Progress = Callable[[str, int, int], None]


class RuntimeSetupError(Exception):
    """下载或安装失败，message 是给用户看的中文。"""


@dataclass(frozen=True)
class Manifest:
    version: str
    url: str
    file: str
    size: int
    sha256: str


def runtime_home(root: Path) -> Path:
    return root / RUNTIME_DIR


def runtime_python(root: Path, windowed: bool = False) -> Path:
    return runtime_home(root) / PYTHON_DIR / ("pythonw.exe" if windowed else "python.exe")


def installed(root: Path) -> bool:
    return runtime_python(root).is_file() and runtime_python(root, windowed=True).is_file()


def load_manifest(root: Path) -> Manifest:
    path = root / MANIFEST
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        return Manifest(str(data["version"]), str(data["url"]), str(data["file"]),
                        int(data["size"]), str(data["sha256"]).lower())
    except FileNotFoundError as exc:
        raise RuntimeSetupError(f"找不到 {path}，没法知道去哪下载运行环境。") from exc
    except (KeyError, ValueError, TypeError) as exc:
        raise RuntimeSetupError(f"{path} 内容不完整：{exc}") from exc


def _sha256(path: Path, progress: Progress | None, total: int) -> str:
    h = hashlib.sha256()
    done = 0
    with path.open("rb") as f:
        for chunk in iter(lambda: f.read(CHUNK * 4), b""):
            h.update(chunk)
            done += len(chunk)
            if progress:
                progress("verify", done, total)
    return h.hexdigest()


def download(m: Manifest, dest: Path, progress: Progress | None = None,
             cancel: threading.Event | None = None, opener=urllib.request.urlopen) -> Path:
    """下载到 dest（.part 续传）。已有完整文件就直接用。返回下载好的 zip 路径。"""
    dest.parent.mkdir(parents=True, exist_ok=True)
    if dest.is_file() and dest.stat().st_size == m.size:
        return dest
    part = dest.with_name(dest.name + ".part")
    have = part.stat().st_size if part.is_file() else 0
    if have > m.size:  # 残留文件比应有的还大，作废重下
        part.unlink()
        have = 0
    req = urllib.request.Request(m.url, headers={"User-Agent": USER_AGENT})
    if have:
        req.add_header("Range", f"bytes={have}-")
    try:
        resp = opener(req, timeout=60)
    except Exception as exc:  # noqa: BLE001 - 网络错误种类很多，统一给中文提示
        raise RuntimeSetupError(f"连不上下载地址：{exc}\n地址：{m.url}") from exc
    with resp:
        status = getattr(resp, "status", 200)
        if have and status != 206:  # 服务器不支持续传：从头下
            have = 0
        mode = "ab" if have else "wb"
        done = have
        with part.open(mode) as out:
            while True:
                if cancel is not None and cancel.is_set():
                    raise RuntimeSetupError("已取消下载。下次打开会接着下。")
                try:
                    chunk = resp.read(CHUNK)
                except Exception as exc:  # noqa: BLE001
                    raise RuntimeSetupError(f"下载中断：{exc}\n下次打开会接着下。") from exc
                if not chunk:
                    break
                out.write(chunk)
                done += len(chunk)
                if progress:
                    progress("download", done, m.size)
    if done != m.size:
        raise RuntimeSetupError(f"下载不完整：{done:,} / {m.size:,} 字节。下次打开会接着下。")
    os.replace(part, dest)
    return dest


def extract(zip_path: Path, root: Path, progress: Progress | None = None) -> Path:
    """解压到 runtime\\python.partial\\，写完再改名成 runtime\\python\\。"""
    home = runtime_home(root)
    staging = home / (PYTHON_DIR + ".partial")
    final = home / PYTHON_DIR
    if staging.exists():
        shutil.rmtree(staging)
    staging.mkdir(parents=True)
    try:
        with zipfile.ZipFile(zip_path) as zf:
            members = zf.infolist()
            total = sum(i.file_size for i in members) or 1
            done = 0
            prefix = PYTHON_DIR + "/"
            for info in members:
                name = info.filename.replace("\\", "/")
                if not name.startswith(prefix):
                    raise RuntimeSetupError(f"运行包结构不对：{name} 不在 {prefix} 下")
                rel = name[len(prefix):]
                if not rel:
                    continue
                target = (staging / rel).resolve()
                if staging.resolve() not in target.parents and target != staging.resolve():
                    raise RuntimeSetupError(f"运行包里有越界路径：{name}")
                if info.is_dir():
                    target.mkdir(parents=True, exist_ok=True)
                    continue
                target.parent.mkdir(parents=True, exist_ok=True)
                with zf.open(info) as src, target.open("wb") as dst:
                    shutil.copyfileobj(src, dst, CHUNK)
                done += info.file_size
                if progress:
                    progress("extract", done, total)
    except zipfile.BadZipFile as exc:
        raise RuntimeSetupError(f"运行包损坏：{exc}") from exc
    if not (staging / "python.exe").is_file():
        raise RuntimeSetupError("运行包里没有 python.exe")
    if final.exists():
        shutil.rmtree(final)
    os.replace(staging, final)
    return final


def install(root: Path, progress: Progress | None = None, cancel: threading.Event | None = None,
            opener=urllib.request.urlopen) -> Path:
    """下载 → 校验 → 解压，全部成功返回 runtime\\python 路径；失败抛 RuntimeSetupError（中文说明）。"""
    m = load_manifest(root)
    zip_path = runtime_home(root) / m.file
    download(m, zip_path, progress, cancel, opener)
    digest = _sha256(zip_path, progress, m.size)
    if digest != m.sha256:
        zip_path.unlink(missing_ok=True)
        raise RuntimeSetupError("运行包校验不通过（文件在传输中损坏或被替换），已删除，请重新下载。")
    final = extract(zip_path, root, progress)
    zip_path.unlink(missing_ok=True)  # 装好就删压缩包，省 400MB
    return final
