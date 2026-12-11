"""Original SVG line icons. No copied assets or icon dependency."""
from functools import lru_cache
from PySide6.QtCore import QByteArray, QRectF, Qt
from PySide6.QtGui import QIcon, QPainter, QPixmap
from PySide6.QtSvg import QSvgRenderer

PATHS = {
    "external-link": '<path d="M14 3h7v7 M21 3 11 13 M10 5H4v16h16v-6"/>',
    "dashboard": '<rect x="3" y="3" width="7" height="7" rx="1.5"/><rect x="14" y="3" width="7" height="7" rx="1.5"/><rect x="3" y="14" width="7" height="7" rx="1.5"/><rect x="14" y="14" width="7" height="7" rx="1.5"/>',
    "folder": '<path d="M3 7V5a1 1 0 011-1h5l2 3h9a1 1 0 011 1v11H3Z"/>',
    "document": '<path d="M5 3h9l5 5v13H5Z M14 3v6h5 M8 13h8 M8 17h6"/>',
    "calendar": '<rect x="3" y="5" width="18" height="16" rx="2"/><path d="M7 3v5 M17 3v5 M3 10h18 M8 14h2 M14 14h2 M8 18h2"/>',
    "table": '<rect x="3" y="4" width="18" height="16" rx="2"/><path d="M3 10h18 M9 10v10 M15 10v10 M3 15h18"/>',
    "rules": '<path d="M4 6h16 M4 12h16 M4 18h16"/><circle cx="8" cy="6" r="2" fill="white"/><circle cx="16" cy="12" r="2" fill="white"/><circle cx="10" cy="18" r="2" fill="white"/>',
    "warning": '<path d="M12 3 22 21H2Z M12 9v5 M12 17v.2"/>',
    "log": '<path d="M7 4h14 M7 10h14 M7 16h14 M3 4h.1 M3 10h.1 M3 16h.1"/>',
    "search": '<circle cx="10.5" cy="10.5" r="6.5"/><path d="m16 16 5 5"/>',
    "copy": '<rect x="8" y="8" width="12" height="13" rx="2"/><path d="M16 8V3H3v13h5"/>',
    "check": '<path d="m5 12 5 5L19 7"/>',
    "close": '<path d="m6 6 12 12 M18 6 6 18"/>',
    "arrow": '<path d="m8 5 7 7-7 7"/>',
    "play": '<path d="m8 4 12 8-12 8Z"/>',
    "pause": '<path d="M8 4v16 M16 4v16"/>',
    "refresh": '<path d="M20 8A8 8 0 106 19 M20 3v6h-6"/>',
    "plus": '<path d="M12 5v14 M5 12h14"/>',
    "save": '<path d="M4 3h14l3 3v15H3V3Z M7 3v6h10V3 M7 21v-7h10v7"/>',
    "chevron": '<path d="m7 10 5 5 5-5"/>',
    "monitor": '<rect x="3" y="4" width="18" height="13" rx="2"/><path d="M8 21h8 M12 17v4"/>',
    "info": '<circle cx="12" cy="12" r="9"/><path d="M12 11v6 M12 7v.1"/>',
}

@lru_cache(maxsize=128)
def svg_bytes(name: str, color: str = "#667085") -> bytes:
    return (f'<svg xmlns="http://www.w3.org/2000/svg" width="24" height="24" viewBox="0 0 24 24" fill="none" stroke="{color}" stroke-width="1.7" stroke-linecap="round" stroke-linejoin="round">{PATHS.get(name, PATHS["document"])}</svg>').encode()

def icon(name: str, color: str = "#667085") -> QIcon:
    result = QIcon()
    renderer = QSvgRenderer(QByteArray(svg_bytes(name, color)))
    for size in [20, 24, 32, 40, 48]:
        pixmap = QPixmap(size, size)
        pixmap.fill(Qt.GlobalColor.transparent)
        painter = QPainter(pixmap)
        renderer.render(painter, QRectF(0, 0, size, size))
        painter.end()
        result.addPixmap(pixmap)
    return result
