"""复用 QuickDice-AI-Project 的 Gemini 通道读取原发票 PDF、ERP 底部汇总与 Document Viewer 附件发票号。

特点：
1. 自动按 PDF 内容 SHA-256 缓存到本地 <output_dir>/pdf-cache/，同一张票不重复花钱。
2. 原发票发送前先自动检测翻转并转正，兼容从左到右（英文）与从右到左（阿语）排版。
3. 附件检查只读发票号，自动兼容 Document Viewer 里横放/倒放的扫描件。
"""
from __future__ import annotations

import base64
import json
from pathlib import Path
import re
from typing import Any

from .bridge import QuickDiceBridge
from .orientation import ensure_upright_pdf
from .paths import atomic_write_text

INVOICE_EXTRACT_PROMPT = """你是沙特采购税务发票信息提取工具。
这张发票可能是英文（从左到右）、阿语（从右到左）或双语混合，也可能是扫描件。
请严格按票面印刷内容提取 JSON，票面没有的字段填空字符串 ""，绝不编造、绝不把买方（Bill To / Customer / العميل）当成卖方（Supplier / Vendor / المورد）。

返回严格 JSON：
{
  "invoice_no": "",
  "invoice_date": "YYYY-MM-DD",
  "supplier_name_en": "",
  "supplier_name_ar": "",
  "supplier_vat": "15位纯数字",
  "supplier_other_id": "CR号码",
  "street_en": "",
  "street_ar": "",
  "additional_address_en": "",
  "additional_address_ar": "",
  "building_number": "4位数字或空",
  "city_en": "",
  "city_ar": "",
  "additional_number": "4位数字或空",
  "province_en": "",
  "province_ar": "",
  "postal_code": "5位数字或空",
  "district_en": "",
  "district_ar": "",
  "country_code": "Saudi Arabia",
  "amount_total": "",
  "vat_total": "",
  "grand_total": "",
  "lines": [
    {
      "item_code": "",
      "description": "单行英文描述，禁止换行",
      "unit": "",
      "qty": "",
      "unit_price": "",
      "discount": "0",
      "amount": "",
      "vat_desc": "",
      "vat": "",
      "total": ""
    }
  ]
}
规则：
1. description 必须是单行英文，有阿语同义词不要重复写两遍，纯阿语请翻译成简明英文。
2. 数字去掉货币符号（SR/SAR）和千分位逗号。
3. supplier_name_en 必须是英文；若票面只有阿语名，请音译+意译为英文名。
4. 只输出 JSON，不要解释。"""

ATTACHMENT_INVNO_PROMPT = """图里是 QuickDice ERP 的 Document Viewer 窗口，里面显示一份 PDF 附件的某一页（可能是横着旋转 90 度或倒着的）。
注意：很多附件的前几页是「付款申请表 / Payment Request / Payment Voucher / 审批单 / 送货单 / PO」，真正的税务发票（Tax Invoice / فاتورة ضريبية）在后面几页。
请判断：
1. 预览区里有没有显示 PDF 文档内容（has_pdf: true/false）；
2. 当前画面里是不是「税务发票页」（is_invoice_page: true/false；如果当前只看到付款申请表、审批单、银行回单、送货单等非发票页，请填 false）；
3. 如果当前画面能看到税务发票，读出发票上印刷的发票号（Tax Invoice No / Invoice Number / رقم الفاتورة）；如果只是付款申请表且没看到税务发票号，invoice_no 填空字符串 ""。
只输出 JSON：{"has_pdf": true, "is_invoice_page": true, "invoice_no": ""}"""

ERP_TOTALS_PROMPT = """图里是 QuickDice ERP 的 VAT Purchase Edit Form 底部汇总栏（深灰条，右侧通常有三个数字：税前 Amount、VAT、含税 Total）。
请只读这三个汇总数字，去掉千分位逗号，读不到填空字符串。
只输出 JSON：{"amount_total": "", "vat_total": "", "grand_total": ""}"""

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
   - clicks 按顺序填 3 个坐标：
     [{"label":"user_id_box","x_norm":...,"y_norm":...},
      {"label":"password_box","x_norm":...,"y_norm":...},
      {"label":"log_on_btn","x_norm":...,"y_norm":...}]（分别是 User ID 输入框中心、Password 输入框中心、Log On 按钮中心）。
4. 如果 QuickDice ERP 已登录但被误点切到了别的页签/模块（如 Finance / Home / Human Resources / Work Order / Sales / Reports / 空白区）：
   - state 填 "erp_other_tab"；
   - 若顶栏看到「VAT Modules」页签但没看到「VAT Purchase Register」图标，clicks 填 [{"label":"VAT Modules","x_norm":...,"y_norm":...}]；
   - 若已看到「VAT Purchase Register」图标，clicks 填 [{"label":"VAT Purchase Register","x_norm":...,"y_norm":...}]；
   - 若需要先点「VAT Modules」再点「VAT Purchase Register」，按顺序给 1~2 个点击点。
5. 如果当前打开的是 VAT Purchase Edit Form 编辑窗口（或上面盖着 Create/Edit Ledger Account / Document Viewer），state 填 "erp_edit_form_open"，clicks 可留空。
6. 如果有弹窗挡住（如 Database Error / 提示框 / Close the application? 确认框）：
   - 绝对禁止点击「Close」「Quit」「退出」「Cancel VAT Purchase」「Delete」「Offline Version」！
   - 只有安全按钮（如「OK」「确定」「继续」「Continue」「Cancel」）才放入 clicks。
7. 如果 QuickDice ERP 被别的窗口挡住或最小化，state 填 "erp_behind_or_minimized"，clicks 留空。
8. 如果屏幕与任务栏里完全看不到 QuickDice ERP（已关闭/闪退），state 填 "erp_closed"，clicks 留空。
只输出 JSON，不要解释。"""


# 默认模型余额不足（HTTP 402）后置 True：本进程后续调用直接改用 Gemini（与发布程序同一处理，2026-12-02 实测 deepseek 402）。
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

    # 兜底：沿用旧逻辑查找 gemini 凭据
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
    """将 PDF 渲染为 JPEG 图片 parts（供不支持原生 PDF 的模型如 DeepSeek 使用）。"""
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
    max_tokens: int = 8192,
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

    # 沿用 HARD-RULES R-06：遇到 429 / 503 限流退避重试（5s → 20s → 45s），每日配额耗尽则直接抛出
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
                _DEFAULT_BACKEND_UNPAYABLE = True  # 余额不足：本进程改用 Gemini，同一请求重试一次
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


def _call_gemini_json(
    bridge: QuickDiceBridge,
    parts: list[dict[str, Any]],
    model: str = "gemini-2.5-flash",
    max_tokens: int = 8192,
    company_id: str | None = None,
) -> dict[str, Any]:
    """兼容旧签名，内部已统一走 QuickDice-AI-Project 当前应用的默认视觉模型。"""
    data, _be = _call_vision_json(bridge, parts, max_tokens=max_tokens, company_id=company_id)
    return data


def _extract_prompt(bridge: QuickDiceBridge) -> str:
    """提示里带上当前公司名，避免模型把买方当成供应商。"""
    mod = bridge.import_module("quickdice.paths")
    name = mod.current_company_label() if mod is not None and hasattr(mod, "current_company_label") else ""
    return INVOICE_EXTRACT_PROMPT + (f"\n买方（不是供应商）是：{name}\n" if name else "")


def recognize_invoice_pdf(
    pdf_path: Path | str,
    pdf_sha: str,
    output_dir: Path | str,
    bridge: QuickDiceBridge,
    force: bool = False,
) -> dict[str, Any]:
    """识别原发票 PDF（带 SHA-256 本地缓存 + 自动转正 + 免费 ZATCA 二维码校验）。"""
    out = Path(output_dir)
    cache_file = out / "pdf-cache" / f"{pdf_sha}.json"
    if not force and pdf_sha and cache_file.is_file():
        try:
            cached = json.loads(cache_file.read_text(encoding="utf-8"))
            if isinstance(cached, dict) and cached.get("invoice_no") is not None:
                return cached
        except Exception:
            pass

    orient = ensure_upright_pdf(pdf_path, out / "_upright")
    src = Path(orient.upright_path)

    be = _select_vision_backend(bridge)
    use_native_pdf = be["provider_kind"] == "gemini" and bool(be.get("capabilities", {}).get("native_pdf", True))
    if use_native_pdf:
        pdf_bytes = src.read_bytes()
        b64 = base64.b64encode(pdf_bytes).decode("ascii")
        parts: list[dict[str, Any]] = [
            {"text": _extract_prompt(bridge)},
            {"inlineData": {"mimeType": "application/pdf", "data": b64}},
        ]
    else:
        img_parts = _pdf_to_jpeg_parts(src)
        parts = [{"text": _extract_prompt(bridge)}, *img_parts]

    result, used_be = _call_vision_json(bridge, parts, max_tokens=4096, backend=be)
    result["_meta"] = {
        "source_pdf": str(pdf_path),
        "pdf_sha256": pdf_sha,
        "rotation_applied": orient.rotation_needed,
        "reading_direction": orient.reading_direction,
        "provider": used_be["provider_kind"],
        "model": used_be["model"],
    }

    # 免费本地 ZATCA 二维码交叉校验（只记警告，绝不覆盖票面值）
    try:
        qr_mod = bridge.import_module("quickdice.zatca_qr")
        if qr_mod and hasattr(qr_mod, "decode_pdf"):
            qr = qr_mod.decode_pdf(Path(pdf_path))
            if qr:
                result["_qr"] = qr if isinstance(qr, dict) else getattr(qr, "__dict__", {})
    except Exception:
        pass

    if pdf_sha:
        atomic_write_text(cache_file, json.dumps(result, ensure_ascii=False, indent=2))
    return result


def read_attachment_page_from_screen(rect: tuple[int, int, int, int], bridge: QuickDiceBridge) -> tuple[bool, str, bool]:
    """截 Document Viewer 窗口图 → 读取 (has_pdf, invoice_no, is_invoice_page)，兼容旋转扫描件与多页付款申请表。"""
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


def read_attachment_invoice_no_from_screen(rect: tuple[int, int, int, int], bridge: QuickDiceBridge) -> tuple[bool, str]:
    """截 Document Viewer 窗口图 → 读取 (has_pdf, invoice_no)（兼容旧调用）。"""
    has_pdf, inv_no, _is_inv = read_attachment_page_from_screen(rect, bridge)
    return has_pdf, inv_no


def _ocr_totals(bridge) -> tuple[str, str, str] | None:
    """本地识别底部合计条（1920×1080 最大化表单），固定读出 Amount / VAT / Total 三个数；不是三个就当没读到。"""
    import re

    from PIL import ImageGrab

    engine_fn = getattr(bridge.import_module("erp_entry"), "_ocr_engine", None)
    engine = engine_fn() if callable(engine_fn) else None
    if engine is None:
        return None
    img = ImageGrab.grab(bbox=(1300, 934, 1918, 964)).convert("RGB")
    img = img.resize((img.width * 2, img.height * 2))
    text = " ".join(t.text or "" for t in engine.recognize(img, 1)).replace(",", "")
    nums = re.findall(r"\d+(?:\.\d+)?", text)
    return (nums[0], nums[1], nums[2]) if len(nums) == 3 else None


def read_erp_bottom_totals_from_screen(form_rect: tuple[int, int, int, int], bridge: QuickDiceBridge) -> tuple[str, str, str]:
    """截 VAT Purchase Edit Form 底部汇总条 → 读取 Amount / VAT / Total。"""
    from PIL import ImageGrab
    import io

    left, top, right, bottom = form_rect
    # 汇总条位于表单底部工具栏上方约 45~120px 处
    bar_box = (left, max(top, bottom - 150), right, max(top + 20, bottom - 40))
    img = ImageGrab.grab(bbox=bar_box).convert("RGB")
    buf = io.BytesIO()
    img.save(buf, format="JPEG", quality=90)
    b64 = base64.b64encode(buf.getvalue()).decode("ascii")
    try:
        data = _call_gemini_json(
            bridge,
            [
                {"text": ERP_TOTALS_PROMPT},
                {"inlineData": {"mimeType": "image/jpeg", "data": b64}},
            ],
            model="gemini-2.5-flash",
            max_tokens=256,
        )
    except Exception:
        # 模型额度用尽（429）时改用本地文字识别：2026-12-04 用它对了 77 张截图，合计全部读对
        nums = _ocr_totals(bridge)
        if nums is None:
            raise
        return nums
    return (
        str(data.get("amount_total") or "").strip(),
        str(data.get("vat_total") or "").strip(),
        str(data.get("grand_total") or "").strip(),
    )


def ai_patrol_diagnose_screen(
    bridge: QuickDiceBridge,
    save_path: Path | None = None,
) -> tuple[dict[str, Any], tuple[int, int]]:
    """AI 巡护：截全屏交视觉模型诊断当前 ERP 状态并返回安全点击坐标。返回 (json_result, (screen_w, screen_h))。"""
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
    # 缩放到 1280 宽加速传输与识别，坐标用 0~1000 归一化还原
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
