"""2026-12-07 凌晨实测：OCR 把「Close the application?」拆成 'Close' + ' the application?' 两段，
逐段找永远找不到；第一下点 Cancel 只激活了窗口，第二下才点掉。"""
import sys
from pathlib import Path
from types import SimpleNamespace

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))

import erp_entry as e  # noqa: E402


class _Img:
    width = height = 10

    def convert(self, *_):
        return self

    def resize(self, *_):
        return self


def _tok(text, box):
    return SimpleNamespace(text=text, box=box)


SPLIT = [_tok("Confirm", [0.35, 0.19, 0.49, 0.30]), _tok("Close", [0.34, 0.40, 0.42, 0.47]),
         _tok(" the application?", [0.40, 0.39, 0.59, 0.48]), _tok("Close", [0.39, 0.59, 0.46, 0.67]),
         _tok("Cancel", [0.56, 0.59, 0.64, 0.67])]


def test_split_tokens_recognized_and_clicked_until_gone(monkeypatch):
    screens = [SPLIT, SPLIT, []]          # 发现 → 第 1 下后还在 → 第 2 下后没了
    engine = SimpleNamespace(recognize=lambda img, n: screens.pop(0))
    clicks = []
    monkeypatch.setattr(e, "_ocr_engine", lambda: engine)
    monkeypatch.setattr(e.keys, "click", lambda x, y, *a: clicks.append((x, y)))
    monkeypatch.setattr(e.time, "sleep", lambda s: None)
    monkeypatch.setattr(e, "log", lambda *a, **k: None)
    import PIL.ImageGrab
    monkeypatch.setattr(PIL.ImageGrab, "grab", lambda **k: _Img())
    assert e._close_confirm_on_screen("测试", force=True) is True
    assert len(clicks) == 2
    left, top, right, _ = e.CONFIRM_REGION
    x, _y = clicks[0]
    assert x == left + int((0.56 + 0.64) / 2 * (right - left))   # 点的是 Cancel，不是 Close


def test_no_confirm_no_click(monkeypatch):
    engine = SimpleNamespace(recognize=lambda img, n: [_tok("Show Records", [0, 0, 1, 1])])
    clicks = []
    monkeypatch.setattr(e, "_ocr_engine", lambda: engine)
    monkeypatch.setattr(e.keys, "click", lambda *a: clicks.append(a))
    import PIL.ImageGrab
    monkeypatch.setattr(PIL.ImageGrab, "grab", lambda **k: _Img())
    assert e._close_confirm_on_screen("测试", force=True) is False
    assert not clicks
