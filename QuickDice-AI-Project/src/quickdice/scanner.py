"""Read-only scan, content fingerprinting, and protected output paths."""
from __future__ import annotations

from dataclasses import dataclass
from hashlib import sha256
import os
from pathlib import Path


PROJECT_ROOT = Path(__file__).resolve().parents[2]
SOURCE_DIRS = ("Screenshots", "Sample-Invoices", "Reference-Data", "Excel-Template", "Requirements")


def is_within(path: Path, parent: Path) -> bool:
    return path == parent or path.is_relative_to(parent)


def validate_output(output: Path, invoice_root: Path, reference_root: Path | None = None) -> Path:
    output, invoice_root = output.resolve(), invoice_root.resolve()
    protected = [PROJECT_ROOT / name for name in SOURCE_DIRS]
    protected.append(invoice_root)
    if reference_root:
        protected.append(reference_root.resolve())
    for folder in protected:
        folder = folder.resolve()
        if is_within(output, folder) or is_within(folder, output):
            raise ValueError(f"分析结果目录不能与原始资料目录重叠：{folder}")
    return output


@dataclass(frozen=True)
class ScannedInvoice:
    source: Path
    relative_path: Path
    cost_center_candidate: str
    fingerprint: str


def scan_invoices(root: Path) -> list[ScannedInvoice]:
    root = root.resolve(strict=True)
    if not root.is_dir():
        raise ValueError("原始发票根目录不是文件夹")
    found: list[ScannedInvoice] = []

    def onerror(error: OSError) -> None:
        raise error  # Do not quietly report an incomplete scan as successful.

    for folder, dirs, files in os.walk(root, followlinks=False, onerror=onerror):
        # Junctions and symlinks may leave the root or form cycles.
        dirs[:] = sorted(d for d in dirs if not (Path(folder) / d).is_symlink()
                         and not (Path(folder) / d).is_junction())
        for name in sorted(files):
            candidate = Path(folder) / name
            if candidate.suffix.casefold() != ".pdf" or candidate.is_symlink():
                continue
            source = candidate.resolve(strict=True)
            if not source.is_relative_to(root):
                continue
            digest = sha256()
            with source.open("rb") as stream:
                for chunk in iter(lambda: stream.read(1024 * 1024), b""):
                    digest.update(chunk)
            found.append(ScannedInvoice(source, source.relative_to(root), source.parent.name,
                                        digest.hexdigest()))
    return sorted(found, key=lambda item: str(item.relative_path).casefold())


def mirrored_path(output_root: Path, relative: Path, suffix: str) -> Path:
    if relative.is_absolute() or ".." in relative.parts:
        raise ValueError("相对路径越界")
    result = (output_root / relative.parent / (relative.name + suffix)).resolve()
    if not result.is_relative_to(output_root.resolve()):
        raise ValueError("结果路径越界")
    return result
