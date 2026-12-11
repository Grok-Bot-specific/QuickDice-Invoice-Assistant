"""复用 QuickDice-AI-Project 视觉通道读取原发票 PDF（仅提取发布核对所需字段）、Document Viewer 附件发票号与 AI 巡护。"""
from __future__ import annotations

import base64
import json
from pathlib import Path
from typing import Any

from .bridge import QuickDiceBridge
from .orientation import ensure_upright_pdf
from .paths import atomic_write_text

INVOICE_HEADER_PROMPT = """你是沙特采购税务发票信息提取工具。
这张发票可能是英文（从左到右）、阿语（从右到左）或双语混合，也可能是扫描件。
请严格按票面印刷内容提取 JSON，票面没有的字段填空字符串 ""，绝不编造。

返回严格 JSON：
{
  "invoice_no": "",
  "invoice_date": "YYYY-MM-DD"
}
规则：
1. invoice_no 为票面印刷的税务发票号（Tax Invoice No / Invoice Number / رقم الفاتورة）。
2. invoice_date 统一转成 YYYY-MM-DD 格式。
3. 只输出 JSON，不要解释。"""

ATTACHMENT_INVNO_PROMPT = """图里是 QuickDice ERP 的 Document Viewer 窗口，里面显示一份 PDF 附件的某一页（可能是横着旋转 90 度或倒着的）。
注意：很多附件的前几页是「付款申请表 / Payment Request / Payment Voucher / 审批单 / 送货单 / PO」，真正的税务发票（Tax Invoice / فاتورة ضريبية）在后面几页。
请判断：
1. 预览区里有没有显示 PDF 文档内容（has_pdf: true/false）；
2. 当前画面里是不是「税务发票页」（is_invoice_page: true/false；如果当前只看到付款申请表、审批单、银行回单、送货单等非发票页，请填 false）；
3. 如果当前画面能看到税务发票，读出发票上印刷的发票号（Tax Invoice No / Invoice Number / رقم الفاتورة）；如果只是付款申请表且没看到税务发票号，invoice_no 填空字符串 ""。
只输出 JSON：{"has_pdf": true, "is_invoice_page": true, "invoice_no": ""}"""

AI_PATROL_PROMPT = """图里是 Windows 电脑全屏截图，我们正在自动化操作 QuickDice ERP，但程序检测不到「VAT Purchase Register」窗口。
请判断当前屏幕状态并给出安全恢复动作，返回严格 JSON：
{
  "state": "erp_company_validator | erp_login_screen | erp_other_tab | erp_edit_form_open | erp_popup_blocking | erp_behind_or_minimized | erp_closed | other",
  "reason": "简短中文说明屏幕看到了什么",
  "clicks": [{"label": "按钮或输入框名称", "x_norm": 0, "y_norm": 0}]
}
规则：
1. x_norm / y_norm 为归一化坐标（0~1000，对应整图宽高的千分比）。
2. 如果看到「QuickDice ERP Solutions : Company Validator」窗口（有 Choose the Company to Login、Online Version、Offline Version、Proceed）：
   - state 填 "erp_company_validator"；
   - clicks 按顺序填 [{"label":"Online Version","x_norm":...,"y_norm":...}, {"label":"Proceed","x_norm":...,"y_norm":...}]；
   - 绝对不要点 Offline Version！必须点 Online Version 和 Proceed！
3. 如果看到 QuickDice ERP 的用户登录框（有 User ID、User Name、Password、Log On）：
   - state 填 "erp_login_screen"；
   - clicks 按顺序填 3 个坐标：user_id_box、password_box、log_on_btn。
4. 如果 QuickDice ERP 已登录但被误点切到了别的页签/模块：
   - state 填 "erp_other_tab"；给出点击 VAT Modules / VAT Purchase Register 的坐标。
5. 如果当前打开的是 VAT Purchase Edit Form 编辑窗口，state 填 "erp_edit_form_open"，clicks 可留空。
6. 如果有弹窗挡住（如 Database Error / Close the application?）：
   - 绝对禁止点击「Close」「Quit」「退出」「Cancel VAT Purchase」「Delete」「Offline Version」！
   - 只有安全按钮（如「OK」「确定」「继续」「Continue」「Cancel」）才放入 clicks。
7. 如果被挡住或最小化填 "erp_behind_or_minimized"；已关闭填 "erp_closed"。
只输出 JSON，不要解释。"""


# 默认模型的账户余额不足（HTTP 402）后置 True：本进程后续调用直接改用 Gemini，不再反复撞 402。
# 2026-12-02 实测：默认模型 deepseek-flash 返回 http_402，发布 CLI 未捕获异常整批退出。
_DEFAULT_BACKEND_UNPAYABLE = False


def _is_payment_error(exc: Exception) -> bool:
    text = f"{exc} {getattr(exc, 'detail', '')}".lower()
    return "http_402" in text or "insufficient balance" in text or "insufficient_quota" in text


def _select_vision_backend(bridge: QuickDiceBridge, company_id: str | None = None) -> dict[str, Any]:
    """优先走 QuickDice-AI-Project 已验证并应用的默认视觉模型（支持 Gemini 与 DeepSeek）。"""
    company_id = str(company_id) if company_id else bridge.default_company_id()
    bridge.ensure_importable()
    from quickdice.fast_batch import ProjectVault, choose_model
    from quickdice.vision.deepseek import DeepSeekProvider
    from quickdice.vision.gemini import GeminiProvider

    vault = ProjectVault(bridge.data_dir)
    try:
        if _DEFAULT_BACKEND_UNPAYABLE:
            raise RuntimeError("默认模型余额不足，改用 Gemini")
        selected = choose_model(bridge.data_dir, str(company_id))
        key = vault.get(str(company_id), selected["profile"]) or ""
        if key:
            prov_kind = str(selected.get("provider") or "gemini").lower()
            provider = DeepSeekProvider() if prov_kind == "deepseek" else GeminiProvider()
            return {
                "provider_kind": prov_kind,
                "provider": provider,
                "model": str(selected["model"]),
                "key": key,
                "capabilities": dict(selected.get("capabilities") or {}),
                "output_limit": int(selected.get("output_limit") or 8192),
            }
    except Exception:
        pass

    key = ""
    for name in ("gemini", "default", "google"):
        key = vault.get(str(company_id), name) or ""
        if key:
            break
    if not key:
        try:
            import sqlite3
            db = bridge.data_dir / "quickdice.sqlite3"
            if db.is_file():
                conn = sqlite3.connect(str(db))
                rows = conn.execute("SELECT id, provider FROM model_profiles").fetchall()
                conn.close()
                for pid, prov in rows:
                    if "gemini" in str(prov or "").lower():
                        key = vault.get(str(company_id), str(pid)) or ""
                        if key:
                            break
        except Exception:
            pass
    if not key:
        raise RuntimeError(f"未在 {bridge.data_dir} 对应的 Windows 凭据管理器里找到可用视觉模型 API Key")
    return {
        "provider_kind": "gemini",
        "provider": GeminiProvider(),
        "model": "gemini-2.5-flash",
        "key": key,
        "capabilities": {"native_pdf": True, "image": True},
        "output_limit": 8192,
    }


def _pdf_to_jpeg_parts(pdf_path: Path, max_pages: int = 6, dpi: int = 160) -> list[dict[str, Any]]:
    import pymupdf as fitz

    parts: list[dict[str, Any]] = []
    doc = fitz.open(str(pdf_path))
    try:
        zoom = dpi / 72.0
        mat = fitz.Matrix(zoom, zoom)
        for idx in range(min(len(doc), max_pages)):
            pix = doc[idx].get_pixmap(matrix=mat, alpha=False)
            jpg_bytes = pix.tobytes("jpeg", jpg_quality=85)
            b64 = base64.b64encode(jpg_bytes).decode("ascii")
            parts.append({"inlineData": {"mimeType": "image/jpeg", "data": b64}})
    finally:
        doc.close()
    return parts


def _call_vision_json(
    bridge: QuickDiceBridge,
    parts: list[dict[str, Any]],
    max_tokens: int = 2048,
    company_id: str | None = None,
    backend: dict[str, Any] | None = None,
) -> tuple[dict[str, Any], dict[str, Any]]:
    import time

    be = backend or _select_vision_backend(bridge, company_id=company_id)
    prov_kind = be["provider_kind"]
    provider = be["provider"]
    model = be["model"]
    key = be["key"]
    eff_tokens = min(max_tokens, int(be.get("output_limit") or max_tokens))

    gen_cfg: dict[str, Any] = {
        "temperature": 0,
        "maxOutputTokens": eff_tokens,
        "responseMimeType": "application/json",
    }
    if prov_kind == "gemini" and model.startswith("gemini-2.5-flash"):
        gen_cfg["thinkingConfig"] = {"thinkingBudget": 0}
    body: dict[str, Any] = {
        "contents": [{"role": "user", "parts": parts}],
        "generationConfig": gen_cfg,
    }
    if prov_kind == "deepseek":
        from quickdice.vision.deepseek import from_gemini
        req_body = from_gemini(body, model)
    else:
        req_body = body

    backoffs = (5, 20, 45)
    daily_markers = ("per day", "per_day", "daily", "requests per day", "perday")
    last_exc: Exception | None = None
    for idx in range(len(backoffs) + 1):
        try:
            data, _meta = provider.generate(model, req_body, key)
            if isinstance(data, dict):
                return data, be
            if isinstance(data, str):
                return json.loads(data), be
            return {}, be
        except Exception as exc:
            global _DEFAULT_BACKEND_UNPAYABLE
            if _is_payment_error(exc) and prov_kind != "gemini" and not _DEFAULT_BACKEND_UNPAYABLE:
                # 默认模型余额不足：本进程改用 Gemini，同一请求重试一次（图片/文字 parts 两边通用）
                _DEFAULT_BACKEND_UNPAYABLE = True
                return _call_vision_json(bridge, parts, max_tokens=max_tokens, company_id=company_id)
            last_exc = exc
            msg = str(exc).lower()
            detail = str(getattr(exc, "detail", "") or "").lower()
            is_daily = any(m in detail for m in daily_markers)
            if ("http_429" in msg or "http_503" in msg) and not is_daily and idx < len(backoffs):
                time.sleep(backoffs[idx])
                continue
            if detail and detail not in msg:
                raise RuntimeError(f"{exc} ({detail[:160]})") from exc
            raise
    if last_exc:
        raise last_exc
    return {}, be


def recognize_invoice_pdf(
    pdf_path: Path | str,
    pdf_sha: str,
    output_dir: Path | str,
    bridge: QuickDiceBridge,
    force: bool = False,
) -> dict[str, Any]:
    """识别原发票 PDF 的发票号与发票日期（先查本地和 inspect 共享缓存，命中 0 费用）。"""
    out = Path(output_dir)
    cache_file = out / "pdf-cache" / f"{pdf_sha}.json"
    if not force and pdf_sha:
        if cache_file.is_file():
            try:
                cached = json.loads(cache_file.read_text(encoding="utf-8"))
                if isinstance(cached, dict) and cached.get("invoice_no") is not None:
                    return cached
            except Exception:
                pass
        shared = bridge.find_shared_pdf_cache(pdf_sha)
        if shared and shared.get("invoice_no") is not None:
            return shared

    orient = ensure_upright_pdf(pdf_path, out / "_upright")
    src = Path(orient.upright_path)

    be = _select_vision_backend(bridge)
    use_native_pdf = be["provider_kind"] == "gemini" and bool(be.get("capabilities", {}).get("native_pdf", True))
    if use_native_pdf:
        pdf_bytes = src.read_bytes()
        b64 = base64.b64encode(pdf_bytes).decode("ascii")
        parts: list[dict[str, Any]] = [
            {"text": INVOICE_HEADER_PROMPT},
            {"inlineData": {"mimeType": "application/pdf", "data": b64}},
        ]
    else:
        img_parts = _pdf_to_jpeg_parts(src)
        parts = [{"text": INVOICE_HEADER_PROMPT}, *img_parts]

    result, used_be = _call_vision_json(bridge, parts, max_tokens=1024, backend=be)
    result["_meta"] = {
        "source_pdf": str(pdf_path),
        "pdf_sha256": pdf_sha,
        "rotation_applied": orient.rotation_needed,
        "reading_direction": orient.reading_direction,
        "provider": used_be["provider_kind"],
        "model": used_be["model"],
    }
    if pdf_sha:
        atomic_write_text(cache_file, json.dumps(result, ensure_ascii=False, indent=2))
    return result


def read_attachment_page_from_screen(rect: tuple[int, int, int, int], bridge: QuickDiceBridge) -> tuple[bool, str, bool]:
    """截 Document Viewer 窗口图 → 读取 (has_pdf, invoice_no, is_invoice_page)。"""
    from PIL import ImageGrab
    import io

    img = ImageGrab.grab(bbox=rect).convert("RGB")
    buf = io.BytesIO()
    img.save(buf, format="JPEG", quality=85)
    b64 = base64.b64encode(buf.getvalue()).decode("ascii")
    data, _be = _call_vision_json(
        bridge,
        [
            {"text": ATTACHMENT_INVNO_PROMPT},
            {"inlineData": {"mimeType": "image/jpeg", "data": b64}},
        ],
        max_tokens=256,
    )
    has_pdf = bool(data.get("has_pdf"))
    inv_no = str(data.get("invoice_no") or "").strip()
    is_inv_page = bool(data.get("is_invoice_page", bool(inv_no)))
    return has_pdf, inv_no, is_inv_page


def ai_patrol_diagnose_screen(
    bridge: QuickDiceBridge,
    save_path: Path | None = None,
) -> tuple[dict[str, Any], tuple[int, int]]:
    """AI 巡护：截全屏交视觉模型诊断当前 ERP 状态并返回安全点击坐标。"""
    from PIL import ImageGrab
    import io

    full = ImageGrab.grab().convert("RGB")
    sw, sh = full.size
    if save_path is not None:
        try:
            save_path.parent.mkdir(parents=True, exist_ok=True)
            full.save(save_path)
        except Exception:
            pass
    resized = full.resize((1280, max(1, int(sh * 1280 / max(1, sw)))))
    buf = io.BytesIO()
    resized.save(buf, format="JPEG", quality=82)
    b64 = base64.b64encode(buf.getvalue()).decode("ascii")
    data, _be = _call_vision_json(
        bridge,
        [
            {"text": AI_PATROL_PROMPT},
            {"inlineData": {"mimeType": "image/jpeg", "data": b64}},
        ],
        max_tokens=512,
    )
    return (data if isinstance(data, dict) else {}), (sw, sh)
