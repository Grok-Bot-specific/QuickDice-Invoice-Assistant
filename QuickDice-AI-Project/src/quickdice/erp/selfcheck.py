"""ERP 运行前置自检。

现场踩过的坑，几乎都能在启动时提前发现：

- RADMIN LAN 断开 → ERP 无法保存/返回，表现为 `Error on Retrieving VAT Purchase Register`
- Q/T 网络盘（QuickDiceDMS）断开 → 附件上传失败，提示"磁盘空间不足"或"用户名或密码不正确"
- 磁盘写满 → 保存失败，提示"磁盘空间不足"
- 分辨率/DPI 变化 → 坐标定位全部偏移，会点错按钮
- ERP 未启动或版本不符 → 选择器/坐标全部失效

设计原则：**宁可启动就拒绝，也不要跑到一半才发现。**
"""
from __future__ import annotations

import ctypes
import os
import re
import shutil
import subprocess
import sys
from dataclasses import dataclass
from pathlib import Path

# 低于该值视为阻断：SQLite 与临时文件都需要空间
MIN_FREE_GB = 1.0
# 点击坐标是按这个屏幕标定的（1920×1080，缩放 125%）。大了小了、缩放不同都会点错位置，必须完全一致
SCREEN = (1920, 1080)
SCREEN_DPI = 120
# ERP 附件服务器的共享名（映射成哪个盘符每家公司不一样）
DMS_SHARE = "quickdicedms"


@dataclass(frozen=True)
class CheckResult:
    name: str
    ok: bool
    detail: str
    blocking: bool = True

    def line(self) -> str:
        flag = "OK  " if self.ok else ("FAIL" if self.blocking else "WARN")
        return f"[{flag}] {self.name:<22} {self.detail}"


def check_radmin() -> CheckResult:
    """RADMIN LAN 断开会导致 ERP 无法保存/返回。

    进程名不可靠（可能是服务、可能被 AnyDesk 等替代、也可能不在本机），
    因此本项只告警不阻断；真正的连通性以网络盘可写性为准（见 check_writable）。
    """
    try:
        output = subprocess.run(
            ["tasklist"], capture_output=True, text=True, timeout=15, errors="ignore"
        ).stdout.lower()
    except Exception as exc:  # noqa: BLE001 - 只需要一个可读原因
        return CheckResult("RADMIN LAN", False, f"无法枚举进程：{type(exc).__name__}", blocking=False)

    for token in ("rserver3", "radmin", "r_server"):
        if token in output:
            return CheckResult("RADMIN LAN", True, f"进程存在（{token}）", blocking=False)
    return CheckResult("RADMIN LAN", False, "未发现 RADMIN 进程（仅提示，以网络盘可写性为准）", blocking=False)


def check_drive(letter: str, *, min_free_gb: float = MIN_FREE_GB) -> CheckResult:
    """检查盘符可用空间。网络盘断开时 disk_usage 会抛异常。"""
    root = f"{letter}:\\"
    try:
        total, _used, free = shutil.disk_usage(root)
    except Exception as exc:  # noqa: BLE001
        return CheckResult(f"盘 {letter}:", False, f"不可访问（网络盘可能已断开）：{type(exc).__name__}")
    free_gb = free / 1e9
    total_gb = total / 1e9
    if free_gb < min_free_gb:
        return CheckResult(f"盘 {letter}:", False, f"可用 {free_gb:.1f} GB / 共 {total_gb:.0f} GB，低于 {min_free_gb} GB")
    return CheckResult(f"盘 {letter}:", True, f"可用 {free_gb:.1f} GB / 共 {total_gb:.0f} GB")


def check_writable(path: Path) -> CheckResult:
    """网络盘仅能列目录不够，必须实测写入——只读挂载会骗过存在性检查。"""
    probe = Path(path) / f".qd-write-probe-{os.getpid()}.tmp"
    try:
        probe.write_bytes(b"probe")
        probe.unlink()
        return CheckResult(f"可写 {path}", True, "写入探测通过")
    except Exception as exc:  # noqa: BLE001
        return CheckResult(f"可写 {path}", False, f"{type(exc).__name__}: {exc}")


def check_erp_process() -> CheckResult:
    try:
        output = subprocess.run(
            ["tasklist"], capture_output=True, text=True, timeout=15, errors="ignore"
        ).stdout.lower()
    except Exception as exc:  # noqa: BLE001
        return CheckResult("ERP 进程", False, f"无法枚举进程：{type(exc).__name__}")
    if "erp.exe" in output:
        return CheckResult("ERP 进程", True, "ERP.exe 正在运行")
    return CheckResult("ERP 进程", False, "ERP.exe 未运行，请先登录并进入 VAT Purchase Register")


def check_screen() -> list[CheckResult]:
    """坐标定位绑定屏幕几何，分辨率/DPI 变化会让所有坐标失效。"""
    try:
        user32 = ctypes.windll.user32
        width = user32.GetSystemMetrics(0)
        height = user32.GetSystemMetrics(1)
    except Exception as exc:  # noqa: BLE001
        return [CheckResult("屏幕分辨率", False, f"读取失败：{type(exc).__name__}", blocking=False)]

    ok = (width, height) == SCREEN
    results = [CheckResult(
        "屏幕分辨率", ok,
        f"{width}×{height}" + ("" if ok else f"，请在 Windows 显示设置里改成 {SCREEN[0]}×{SCREEN[1]}，否则会点错位置"),
    )]
    try:
        dpi = primary_dpi()
    except Exception:
        results.append(CheckResult("屏幕缩放", True, "未能读取，跳过", blocking=False))
        return results
    ok = dpi == SCREEN_DPI
    results.append(CheckResult(
        "屏幕缩放", ok,
        f"{dpi * 100 // 96}%" + ("" if ok else f"，请在 Windows 显示设置里改成 {SCREEN_DPI * 100 // 96}%，否则会点错位置"),
    ))
    return results


def check_save_hotkey() -> CheckResult:
    """Ctrl+S 被别的软件注册成全局快捷键时，ERP 收不到，保存会静默失败（2026-12-03 通宵疑似如此）。"""
    user32 = ctypes.WinDLL("user32", use_last_error=True)
    if user32.RegisterHotKey(None, 0xB001, 0x0002, ord("S")):
        user32.UnregisterHotKey(None, 0xB001)
        return CheckResult("保存快捷键", True, "Ctrl+S 可用")
    return CheckResult("保存快捷键", False, "Ctrl+S 被其他软件占用，ERP 收不到保存命令，请先关掉那个软件（截图、翻译、AI 助手类常见）")


def primary_dpi() -> int:
    """主显示器当前的缩放（96 = 100%，120 = 125%）。"""
    from ctypes import wintypes
    user32 = ctypes.windll.user32
    user32.MonitorFromPoint.restype = wintypes.HMONITOR
    user32.MonitorFromPoint.argtypes = [wintypes.POINT, wintypes.DWORD]
    x, y = wintypes.UINT(), wintypes.UINT()
    monitor = user32.MonitorFromPoint(wintypes.POINT(0, 0), 1)
    if ctypes.windll.shcore.GetDpiForMonitor(wintypes.HMONITOR(monitor), 0, ctypes.byref(x), ctypes.byref(y)):
        raise OSError("GetDpiForMonitor")
    return int(x.value)


def screen_problem() -> str:
    """屏幕不符合要求时返回中文说明，符合返回空串。检票、发布开工前也用它。"""
    _ensure_dpi_aware()
    return "；".join(f"{r.name} {r.detail}" for r in check_screen() if r.blocking and not r.ok)


def local_drives() -> tuple[str, ...]:
    """本机真正会用到的盘：系统盘 + 数据 / 产物 / 识别结果所在的盘。不写死 C、D、E。"""
    from ..paths import DATA_DIR, EXTRACTION_DIR, OUTPUT_DIR
    roots = [os.environ.get("SystemDrive") or "C:", DATA_DIR, OUTPUT_DIR, EXTRACTION_DIR]
    letters = [Path(r).drive[:1].upper() for r in roots if re.match(r"[A-Za-z]:", Path(r).drive)]
    return tuple(dict.fromkeys(letters))


def mapped_drives() -> dict[str, str]:
    """已映射的网络盘 {盘符: 共享路径}，断开的也算。"""
    import winreg
    found: dict[str, str] = {}
    try:
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, "Network") as root:
            for i in range(winreg.QueryInfoKey(root)[0]):
                letter = winreg.EnumKey(root, i)
                with winreg.OpenKey(root, letter) as key:
                    found[letter.upper()] = str(winreg.QueryValueEx(key, "RemotePath")[0])
    except OSError:
        pass
    for letter in "ABCDEFGHIJKLMNOPQRSTUVWXYZ":  # 登录脚本临时映射的不在注册表里
        if letter not in found and ctypes.windll.kernel32.GetDriveTypeW(f"{letter}:\\") == 4:
            buf, size = ctypes.create_unicode_buffer(520), ctypes.c_ulong(520)
            if ctypes.windll.mpr.WNetGetConnectionW(f"{letter}:", buf, ctypes.byref(size)) == 0:
                found[letter] = buf.value
    return found


def dms_drives(erp_title: str = "", mapped: dict[str, str] | None = None) -> tuple[str, ...]:
    """必须可写的附件网络盘。当前账套的一定要查；别家账套的，连着才查，断开是正常的。

    ERP 标题里有账套简称，例如「…Company(ABCD) QuickDice ERP」，附件服务器就叫 \\\\ABCD\\...。
    """
    mapped = mapped_drives() if mapped is None else mapped
    dms = {k: v for k, v in mapped.items() if DMS_SHARE in v.lower()}
    codes = [c.lower() for c in re.findall(r"\((\w+)\)", erp_title or "")]
    own = [k for k, v in dms.items() if v.lower().lstrip("\\").split("\\")[0] in codes]
    others = [k for k in dms if k not in own and Path(f"{k}:\\").exists()]
    return tuple(own + others) if own or others else tuple(dms)


def _ensure_dpi_aware() -> None:
    """未声明 DPI 感知时 GetSystemMetrics 返回虚拟化尺寸（125% 缩放下 1920×1080 会读成 1536×864）。"""
    try:
        ctypes.windll.shcore.SetProcessDpiAwareness(2)
    except Exception:
        try:
            ctypes.windll.user32.SetProcessDPIAware()
        except Exception:
            pass


def run(drive_letters: tuple[str, ...] = (), writable_paths: tuple[Path, ...] = ()) -> tuple[list[CheckResult], bool]:
    """执行全部检查，返回 (结果列表, 是否允许继续)。"""
    _ensure_dpi_aware()
    results: list[CheckResult] = [
        check_radmin(),
        check_erp_process(),
    ]
    results += [check_drive(letter) for letter in drive_letters or local_drives()]
    results += [check_writable(path) for path in writable_paths]
    results += check_screen()
    results.append(check_save_hotkey())
    allowed = all(item.ok for item in results if item.blocking)
    return results, allowed


def main(argv: list[str] | None = None) -> int:
    argv = list(sys.argv[1:] if argv is None else argv)
    # 原写法在生成器外引用 a，带 --drives= 必 NameError（A9）
    drives_arg = next((a for a in argv if a.startswith("--drives=")), None)
    drives = (tuple(d.strip() for d in drives_arg.split("=", 1)[1].split(",") if d.strip())
              if drives_arg else local_drives())
    writable = []
    for arg in argv:
        if arg.startswith("--write="):
            writable.append(Path(arg.split("=", 1)[1]))
    if any(a.startswith("--net-drives") for a in argv):
        # 网络盘必须实测写入：RADMIN 断开后盘符可能仍在，但写入会失败。
        drives += dms_drives()
        writable += [Path(f"{letter}:\\") for letter in dms_drives()]

    results, allowed = run(tuple(drives), tuple(writable))
    for item in results:
        print(item.line())

    blocking = [item for item in results if not item.ok and item.blocking]
    print()
    if allowed:
        print("自检通过，可以开始录入。")
        return 0
    print(f"自检未通过：{len(blocking)} 项阻断。修复后再启动，不要带着问题跑批。")
    for item in blocking:
        print(f"  - {item.name}：{item.detail}")
    return 2


if __name__ == "__main__":
    raise SystemExit(main())
