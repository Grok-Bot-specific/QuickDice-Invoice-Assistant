"""Side-by-side comparisons of actual Qt widget captures, no synthetic UI images."""
from pathlib import Path
from PySide6.QtCore import Qt
from PySide6.QtGui import QColor, QFont, QImage, QPainter
from PySide6.QtWidgets import QApplication

root=Path(__file__).resolve().parents[1]
app=QApplication([])
folder=root/"docs/phase1.5"
names=["dashboard","folders","dates","excel","stock","exceptions","logs"]
for index,name in enumerate(names,1):
    before=QImage(str(folder/"before"/f"gui-{index}-{name}.png"))
    after=QImage(str(folder/"1920x1080-125"/f"{index:02d}-{name}.png"))
    if before.isNull() or after.isNull():
        raise RuntimeError(f"Missing comparison source: {name}")
    image=QImage(1640,570,QImage.Format.Format_RGB32)
    image.fill(QColor("#F7F8FA"))
    painter=QPainter(image)
    painter.setFont(QFont("Microsoft YaHei UI",13))
    painter.setPen(QColor("#202434"))
    painter.drawText(20,30,"Before · v0.1.0")
    painter.drawText(840,30,"After · v0.1.5")
    for source,x in [(before,20),(after,840)]:
        scaled=source.scaled(780,510,Qt.AspectRatioMode.KeepAspectRatio,Qt.TransformationMode.SmoothTransformation)
        painter.drawImage(x,48,scaled)
    painter.end()
    image.save(str(folder/f"compare-{index:02d}-{name}.png"))
print("Seven before/after comparison images created from real GUI captures")
