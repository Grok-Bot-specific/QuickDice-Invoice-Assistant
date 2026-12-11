"""PDF 页面方向矫正。

扫描件有三种典型歪法：整页倒置（180）、横向（90/270）、以及本来就正的。
仅靠图像投影只能区分"竖/横"，分不出 0 与 180（二者投影完全对称），
所以最终方向交给视觉模型判定，投影只用来做快速预筛和兜底。

用法：
    python -m quickdice.pdf.orient --paths a.pdf b.pdf --report  # 只检测
    python -m quickdice.pdf.orient --dir <发票目录> --out <输出目录>
"""
from __future__ import annotations

import argparse
import io
import json
import sys
from pathlib import Path

import pymupdf

RENDER_DPI = 110
MAX_SIDE = 1100


def render(page, dpi: int = RENDER_DPI) -> bytes:
    pix = page.get_pixmap(dpi=dpi)
    return pix.tobytes("png")


def _shrink(png: bytes) -> bytes:
    from PIL import Image
    with Image.open(io.BytesIO(png)) as im:
        im = im.convert("L")
        w, h = im.size
        scale = min(1.0, MAX_SIDE / float(max(w, h)))
        if scale < 1.0:
            im = im.resize((int(w * scale), int(h * scale)))
        buf = io.BytesIO()
        im.save(buf, format="PNG")
        return buf.getvalue()


def projection_score(png: bytes) -> float:
    """文字行投影分数：正的、横排文字会形成强横向条带，方差最大。"""
    import cv2
    import numpy as np
    arr = np.frombuffer(png, dtype=np.uint8)
    img = cv2.imdecode(arr, cv2.IMREAD_GRAYSCALE)
    if img is None:
        return 0.0
    # 二值化（反色：墨为 1）
    _, bw = cv2.threshold(img, 0, 255, cv2.THRESH_BINARY_INV + cv2.THRESH_OTSU)
    rows = bw.sum(axis=1, dtype=np.float64)
    return float(rows.var())


def text_line_count(png: bytes, axis: int = 0) -> int:
    """数"文本行"条带数量。

    正向排版时，沿纵向（axis=0）会看到一条条文字带：有墨-无墨反复切换；
    整页转了 90/270 后，这些条带变成竖向，纵向切换次数骤减。
    这个判据是纯几何的，确定性好，用来定"竖 / 横"。
    """
    import cv2
    import numpy as np
    arr = np.frombuffer(png, dtype=np.uint8)
    img = cv2.imdecode(arr, cv2.IMREAD_GRAYSCALE)
    if img is None:
        return 0
    _, bw = cv2.threshold(img, 0, 255, cv2.THRESH_BINARY_INV + cv2.THRESH_OTSU)
    profile = bw.sum(axis=axis, dtype=np.float64) / (bw.shape[1 - axis] * 255.0)
    ink = profile > 0.015
    # 从"无墨"进入"有墨"的次数 = 条带数
    return int(np.sum(ink[1:] & ~ink[:-1]))


def ink_aspect(png: bytes) -> float:
    """墨迹外框的宽高比。

    A4 竖版页面里，如果内容墨迹本身是横的（宽>高），说明扫描时整页转了 90/270。
    这个判据只看几何、不看模型，因此完全确定，用来给模型答案做交叉校验。
    """
    import cv2
    import numpy as np
    arr = np.frombuffer(png, dtype=np.uint8)
    img = cv2.imdecode(arr, cv2.IMREAD_GRAYSCALE)
    if img is None:
        return 0.0
    _, bw = cv2.threshold(img, 0, 255, cv2.THRESH_BINARY_INV + cv2.THRESH_OTSU)
    cols = np.where(bw.sum(axis=0) > bw.shape[0] * 0.002)[0]
    rows = np.where(bw.sum(axis=1) > bw.shape[1] * 0.002)[0]
    if len(cols) < 10 or len(rows) < 10:
        return 0.0
    w = cols[-1] - cols[0]
    h = rows[-1] - rows[0]
    return float(w) / float(h) if h else 0.0


def orientation_class(png: bytes) -> str:
    """portrait(0/180) 或 landscape(90/270)。"""
    ratio = ink_aspect(png)
    if ratio <= 0:
        return "unknown"
    return "landscape" if ratio > 1.15 else "portrait"


def ask_prompt(candidates: list[int]) -> str:
    options = " 或 ".join(str(c) for c in candidates)
    return (
        "这是一张发票扫描页。请判断：要让纸面上的文字正向可读，"
        f"需要顺时针旋转多少度？只能在 {options} 里选一个。"
    )


def ask_model_retry(png: bytes, candidates: list[int] | None = None,
                    tries: int = 4) -> int:
    """模型调用带退避重试：这张网经常 503/429，且同一 Key 并发会限流。"""
    import time
    last = None
    for attempt in range(tries):
        try:
            return ask_model(png, candidates)
        except RuntimeError as exc:
            last = exc
            if "http_429" in str(exc) or "http_503" in str(exc):
                time.sleep(5.0 * (attempt + 1))
                continue
            break
    raise RuntimeError(f"方向判定失败：{last}")


def decide_offline(png: bytes, landscape_angle: int = 270) -> dict:
    """不调模型：只判竖/横，横向按给定角度（默认 270°）转正。

    实测手机扫描的两张横票都是"内容逆时针转了 90°"，即需要顺时针 270°；
    模型不可用（限流/断网）时用它兜底，并在报告里标记 needs_review。
    """
    cls = orientation_class(png)
    if cls == "landscape":
        return {"need_rotate": landscape_angle, "class": cls,
                "confident": False, "reason": "未调用模型，按默认角度转正"}
    return {"need_rotate": 0, "class": cls, "confident": cls == "portrait",
            "reason": "" if cls == "portrait" else "几何判不出"}


def decide(png: bytes) -> dict:
    """几何定竖横，模型只在两个候选里定 0/180 或 90/270。

    投影判据对"竖/横"是确定的，模型只负责区分正/倒，错的空间减半；
    模型答案不在候选集内说明它没看懂，直接判为不可信、不旋转。
    """
    cls = orientation_class(png)
    if cls == "portrait":
        candidates = [0, 180]
    elif cls == "landscape":
        candidates = [90, 270]
    else:
        candidates = [0, 90, 180, 270]
    try:
        need = ask_model_retry(png, candidates)
    except RuntimeError as exc:
        return {"need_rotate": 0, "class": cls, "confident": False,
                "reason": f"模型不可用：{exc}"}
    return {"need_rotate": need, "class": cls, "confident": cls != "unknown",
            "reason": "" if cls != "unknown" else "几何判不出竖横，仅采信模型"}


def ask_model(png: bytes, candidates: list[int] | None = None,
              model: str = "gemini-2.5-flash") -> int:
    """问视觉模型该页需要顺时针旋转多少度。"""
    import base64
    from ..fast_batch import ProjectVault
    from ..vision.gemini import GeminiProvider, VisionError

    from ..paths import DATA_DIR, current_company_id
    # 公司 id 取当前账套（A6：原来写死 "2"，换账套读不到 Key）
    company = current_company_id()
    key = ProjectVault(DATA_DIR).get(company, "gemini")
    if not key:
        raise RuntimeError(f"未取到 API Key（{DATA_DIR} 命名空间，公司 {company}）")
    options = candidates or [0, 90, 180, 270]
    body = {
        "contents": [{
            "role": "user",
            "parts": [
                {"text": ask_prompt(options)},
                {"inline_data": {"mime_type": "image/png",
                                 "data": base64.b64encode(png).decode("ascii")}},
            ],
        }],
        "generationConfig": {
            "responseMimeType": "application/json",
            "responseJsonSchema": {
                "type": "object",
                "properties": {"rotation": {"type": "integer", "enum": options}},
                "required": ["rotation"],
            },
            "temperature": 0,
            "maxOutputTokens": 32,
            "thinkingConfig": {"thinkingBudget": 0},
        },
    }
    try:
        data, _meta = GeminiProvider().generate(model, body, key)
    except VisionError as exc:
        raise RuntimeError(f"方向判定失败：{exc}") from None
    rotation = int(data.get("rotation", options[0]))
    if rotation not in options:
        raise RuntimeError(f"模型返回非法角度：{rotation}")
    return rotation


def detect(path: Path, use_model: bool = True, landscape_angle: int = 270) -> list[dict]:
    """返回每页的方向判定结果（不修改文件）。"""
    out = []
    with pymupdf.open(path) as doc:
        for index, page in enumerate(doc, 1):
            small = _shrink(render(page))
            current = page.rotation
            verdict = decide(small) if use_model else decide_offline(small, landscape_angle)
            need = verdict["need_rotate"]
            meta = {k: v for k, v in verdict.items() if k != "need_rotate"}
            out.append({"page": index, "pdf_rotation": current,
                        "need_rotate": need, "total": (current + need) % 360, **meta})
    return out


def crop_ink(img, margin: int = 12):
    """裁掉旋转后留下的大片空白，只保留纸面内容。"""
    import numpy as np
    gray = img.convert("L")
    arr = np.array(gray)
    mask = arr < 235
    rows = np.where(mask.any(axis=1))[0]
    cols = np.where(mask.any(axis=0))[0]
    if len(rows) < 20 or len(cols) < 20:
        return img
    top, bottom = max(0, rows[0] - margin), min(arr.shape[0], rows[-1] + margin)
    left, right = max(0, cols[0] - margin), min(arr.shape[1], cols[-1] + margin)
    return img.crop((left, top, right, bottom))


def apply(path: Path, out_path: Path, use_model: bool = True,
          landscape_angle: int = 270, dpi: int = 200) -> list[dict]:
    """按判定结果重建 PDF：渲染 → 旋转 → 按转正后的尺寸落页。

    只改 /Rotate 会让页面外框变成横向（内容正了但纸张横着），
    这里直接重建成"内容正、纸张方向也对"的新页面。
    """
    import io as _io
    from PIL import Image

    results: list[dict] = []
    out = pymupdf.open()
    with pymupdf.open(path) as doc:
        for index, page in enumerate(doc, 1):
            small = _shrink(render(page))
            verdict = decide(small) if use_model else decide_offline(small, landscape_angle)
            need = verdict["need_rotate"]
            pix = page.get_pixmap(dpi=dpi)
            img = Image.open(_io.BytesIO(pix.tobytes("png"))).convert("RGB")
            if need:
                # PIL 的 rotate 是逆时针；这里要顺时针 need 度
                img = img.rotate(-need, expand=True)
            img = crop_ink(img)
            buf = _io.BytesIO()
            img.save(buf, format="PNG")
            w_pt = img.width * 72.0 / dpi
            h_pt = img.height * 72.0 / dpi
            new_page = out.new_page(width=w_pt, height=h_pt)
            new_page.insert_image(new_page.rect, stream=buf.getvalue())
            results.append({"page": index, "pdf_rotation": page.rotation,
                            "need_rotate": need, "size": [round(w_pt), round(h_pt)],
                            "confident": verdict.get("confident", False)})
    out_path.parent.mkdir(parents=True, exist_ok=True)
    out.save(out_path, garbage=3, deflate=True)
    out.close()
    return results


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description="PDF 页面方向矫正")
    parser.add_argument("--paths", nargs="*", default=[])
    parser.add_argument("--dir")
    parser.add_argument("--out", help="输出目录；不给则只检测")
    parser.add_argument("--no-model", action="store_true", help="只用几何判据，不调模型")
    parser.add_argument("--landscape-angle", type=int, default=270,
                        help="--no-model 时横向页转正角度（顺时针，默认 270）")
    parser.add_argument("--json", action="store_true")
    args = parser.parse_args(argv)

    targets = [Path(p) for p in args.paths]
    if args.dir:
        targets += sorted(Path(args.dir).rglob("*.pdf"))
    if not targets:
        parser.error("需要 --paths 或 --dir")

    report = []
    for path in targets:
        try:
            if args.out:
                out_path = Path(args.out) / path.name
                pages = apply(path, out_path, use_model=not args.no_model,
                              landscape_angle=args.landscape_angle)
                report.append({"file": str(path), "output": str(out_path), "pages": pages})
                rotated = sum(1 for p in pages if p["need_rotate"])
                print(f"{path.name}: 已输出 {len(pages)} 页，矫正 {rotated} 页 → {out_path}")
            else:
                pages = detect(path, use_model=not args.no_model,
                               landscape_angle=args.landscape_angle)
                report.append({"file": str(path), "pages": pages})
                flags = [f"p{p['page']}={p['need_rotate']}" for p in pages if p["need_rotate"]]
                unsure = [f"p{p['page']}" for p in pages if not p.get("confident")]
                note = f"（待人工确认：{'、'.join(unsure)}）" if unsure else ""
                print(f"{path.name}: {len(pages)} 页，需旋转 {', '.join(flags) or '无需'}{note}")
        except Exception as exc:
            report.append({"file": str(path), "error": f"{type(exc).__name__}: {exc}"})
            print(f"{path.name}: 失败 {exc}", file=sys.stderr)

    if args.json:
        print(json.dumps(report, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
