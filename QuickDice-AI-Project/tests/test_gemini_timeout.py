"""R-120：识别请求（generateContent）超时 180s，数 token 仍 45s。"""
from quickdice.vision import gemini


class _Conn:
    seen = []

    def __init__(self, host, timeout, context):
        _Conn.seen.append(timeout)

    def request(self, *a, **k):
        raise OSError("offline")

    def close(self):
        pass


def test_generate_uses_long_timeout(monkeypatch):
    monkeypatch.setattr(gemini.http.client, "HTTPSConnection", _Conn)
    _Conn.seen.clear()
    for op in ("generateContent", "countTokens"):
        try:
            gemini.GeminiProvider().post("gemini-3.5-flash", op, {}, "k")
        except gemini.VisionError:
            pass
    assert _Conn.seen == [180, 45]
