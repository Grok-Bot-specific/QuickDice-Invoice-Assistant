"""Resolve this project's known former location without rewriting audit records."""
from pathlib import Path, PureWindowsPath
import hashlib

OLD_ROOT=PureWindowsPath(r'D:\QuickDice-AI-Project')
ROOT=Path(__file__).resolve().parents[2]

def relocated(value, *, expected_sha=None):
    """Only map the former project tree to an existing new resource.

    For an invoice, callers must supply its recorded PDF hash. External paths
    remain untouched. The original value is never edited on disk.
    """
    original=Path(value)
    try:relative=PureWindowsPath(str(value)).relative_to(OLD_ROOT)
    except ValueError:return original
    if '..' in relative.parts:return original
    target=ROOT.joinpath(*relative.parts)
    if not target.exists() or not target.resolve().is_relative_to(ROOT.resolve()):return original
    if expected_sha:
        if not target.is_file():return original
        with target.open('rb') as stream:
            digest=hashlib.file_digest(stream,'sha256').hexdigest()
        if digest.lower()!=str(expected_sha).lower():return original
    return target
