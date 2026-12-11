"""识别数据清理：只保留当前路径待录票的最新一份正式识别结果（2026-11-22 用户要求）。"""
import hashlib
import json
import os
import time

from quickdice import recognition_ledger as rl
from quickdice.cleanup import prune_recognition_data


def _write(base, batch, sha, fingerprint="seven-fields-a4-v1", age=0):
    d = base / batch
    d.mkdir(parents=True, exist_ok=True)
    (d / "batch.json").write_text(json.dumps({"rule_fingerprint": fingerprint}), encoding="utf-8")
    p = d / f"{sha[:6]}.extraction.json"
    p.write_text(json.dumps({"candidate": {"sha256": sha}}), encoding="utf-8")
    (d / f"{sha[:6]}.review.json").write_text("{}", encoding="utf-8")
    if age:
        t = time.time() - age
        os.utime(p, (t, t))
    return p


def test_prune_keeps_only_pending_latest(tmp_path):
    inv = tmp_path / "inv"
    inv.mkdir()
    pending = inv / "A-1 2026-10-01.pdf"
    pending.write_bytes(b"%PDF pending")
    entered = inv / "PUR-2026-000001=1001=B-1.pdf"
    entered.write_bytes(b"%PDF entered")
    sha = lambda p: hashlib.sha256(p.read_bytes()).hexdigest()
    other_sha = hashlib.sha256(b"other path").hexdigest()
    base = tmp_path / "out" / ("company-" + hashlib.sha256(b"7").hexdigest()[:16]) / "phase2ba3-ai"
    old = _write(base, "b-old", sha(pending), age=3600)
    new = _write(base, "b-new", sha(pending))
    verify = _write(base, "b-verify", sha(pending), fingerprint="verify-pass-v1")
    done = _write(base, "b-done", sha(entered))
    gone = _write(base, "b-gone", other_sha)
    rl.mark_many({sha(entered): "B-1", other_sha: "C-1", sha(pending): "A-1"}, company="Co")

    stats = prune_recognition_data(tmp_path / "out", 7, inv, "Co")
    assert new.exists() and new.with_name(new.name.replace(".extraction.json", ".review.json")).exists()
    assert not old.exists() and not verify.exists() and not done.exists() and not gone.exists()
    assert not (base / "b-done").exists() and not (base / "b-gone").exists()   # 删空的批次目录一并删
    assert stats["kept"] == 1
    # 被删数据的票从识别台账移除（换回旧路径能重新识别）；待录票仍在台账
    assert rl.recognized_shas("Co") == {sha(pending)}


def test_prune_does_nothing_without_invoice_root(tmp_path):
    base = tmp_path / "out" / ("company-" + hashlib.sha256(b"7").hexdigest()[:16]) / "phase2ba3-ai"
    p = _write(base, "b", "x" * 64)
    assert prune_recognition_data(tmp_path / "out", 7, "", "Co")["removed_files"] == 0
    assert p.exists()
