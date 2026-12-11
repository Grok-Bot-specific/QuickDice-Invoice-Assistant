"""屏幕录制（mss 采样 + ffmpeg 编码），用于把 ERP 真机测试过程留档。

为什么不用 ffmpeg 的 gdigrab：这台机器 125% DPI 的 1920×1080 桌面上，
gdigrab 实时抓屏只能跑到 1~4 fps，且 speed < 1 会让时间轴持续落后，
录出来的视频比实际短，关键步骤会丢。mss 走 GDI BitBlt，单帧约 20ms，
按固定节拍采样再管道给 ffmpeg，时长准确、不累积延迟。

用法：
    python scripts/screen_record.py --out output/recordings/x.mkv --fps 2
停止：Ctrl+C（ffmpeg 正常收尾，索引完整）
"""
from __future__ import annotations

import argparse
import subprocess
import time
from pathlib import Path


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--out", required=True, help="输出文件（.mkv 更耐中断）")
    parser.add_argument("--fps", type=float, default=2.0, help="采样帧率，默认 2")
    parser.add_argument("--width", type=int, default=1600, help="输出宽度，高度等比")
    parser.add_argument("--seconds", type=float, default=0, help="到点自动停止；0 表示一直录")
    parser.add_argument("--stop-file", default="", help="该文件出现即停止，用于外部优雅收尾")
    args = parser.parse_args(argv)

    from mss import MSS

    with MSS() as sct:
        monitor = sct.monitors[1]
        width, height = monitor["width"], monitor["height"]
        out_width = min(args.width, width)
        out_height = int(height * out_width / width / 2) * 2  # yuv420p 要求偶数
        cmd = [
            "ffmpeg", "-y", "-loglevel", "error",
            "-f", "rawvideo", "-pixel_format", "bgra",
            "-video_size", f"{width}x{height}", "-framerate", str(args.fps), "-i", "-",
            "-vf", f"scale={out_width}:{out_height}",
            "-c:v", "libx264", "-preset", "ultrafast", "-crf", "30",
            "-pix_fmt", "yuv420p", args.out,
        ]
        proc = subprocess.Popen(cmd, stdin=subprocess.PIPE)
        print(f"录制开始 {width}x{height} → {out_width}x{out_height} @{args.fps}fps", flush=True)
        interval = 1.0 / args.fps
        frames = 0
        started = time.time()
        next_at = started
        try:
            while True:
                if args.seconds and time.time() - started >= args.seconds:
                    print("\n到时停止。", flush=True)
                    break
                if args.stop_file and Path(args.stop_file).exists():
                    print("\n收到停止文件，收尾中…", flush=True)
                    break
                shot = sct.grab(monitor)
                proc.stdin.write(shot.bgra)
                frames += 1
                next_at += interval
                delay = next_at - time.time()
                if delay > 0:
                    time.sleep(delay)
                else:
                    next_at = time.time()  # 落后就重置节拍，不让误差累积
                if frames % int(args.fps * 30) == 0:
                    print(f"  已录 {frames} 帧 / {time.time() - started:.0f}s", flush=True)
        except KeyboardInterrupt:
            print("\n收到停止信号，正在收尾…", flush=True)
        finally:
            try:
                if proc.stdin:
                    proc.stdin.close()
            except Exception:
                pass
            try:
                proc.wait(timeout=90)
            except subprocess.TimeoutExpired:
                proc.kill()
    elapsed = time.time() - started
    print(f"录制结束：{frames} 帧 / {elapsed:.0f}s → {args.out}", flush=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
