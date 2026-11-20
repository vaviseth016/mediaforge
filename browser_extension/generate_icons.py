"""Generate crisp PNG and SVG icons for the MediaForge Browser Extension."""

from pathlib import Path
from PySide6.QtCore import QPointF, QRectF, Qt
from PySide6.QtGui import QBrush, QColor, QFont, QGuiApplication, QLinearGradient, QPainter, QPainterPath, QPen, QPixmap

app = QGuiApplication([])

out_dir = Path(__file__).resolve().parent / "icons"
out_dir.mkdir(parents=True, exist_ok=True)

sizes = [16, 32, 48, 128]

for size in sizes:
    pixmap = QPixmap(size, size)
    pixmap.fill(Qt.transparent)

    painter = QPainter(pixmap)
    painter.setRenderHint(QPainter.Antialiasing)
    painter.setRenderHint(QPainter.SmoothPixmapTransform)

    # Background rounded square with dark gradient
    grad = QLinearGradient(0, 0, size, size)
    grad.setColorAt(0.0, QColor("#1C1C26"))
    grad.setColorAt(1.0, QColor("#101016"))

    radius = size * 0.22
    painter.setBrush(QBrush(grad))
    painter.setPen(QPen(QColor("#D4AF37"), max(1.0, size * 0.04)))
    inset = max(0.5, size * 0.04)
    painter.drawRoundedRect(QRectF(inset, inset, size - 2 * inset, size - 2 * inset), radius, radius)

    # Draw stylized arrow down / lightning emblem in Titanium Gold
    arrow_color = QColor("#D4AF37")
    painter.setBrush(QBrush(arrow_color))
    painter.setPen(Qt.NoPen)

    cx = size / 2.0
    cy = size / 2.0

    path = QPainterPath()
    # Down arrow with top bar
    w = size * 0.46
    h = size * 0.46

    # Draw arrow head
    path.moveTo(cx, cy + h * 0.45)
    path.lineTo(cx - w * 0.45, cy - h * 0.05)
    path.lineTo(cx - w * 0.18, cy - h * 0.05)
    path.lineTo(cx - w * 0.18, cy - h * 0.45)
    path.lineTo(cx + w * 0.18, cy - h * 0.45)
    path.lineTo(cx + w * 0.18, cy - h * 0.05)
    path.lineTo(cx + w * 0.45, cy - h * 0.05)
    path.closeSubpath()

    painter.drawPath(path)
    painter.end()

    out_file = out_dir / f"icon{size}.png"
    pixmap.save(str(out_file), "PNG")
    print(f"Generated {out_file} ({size}x{size})")

# Also write icon.svg
svg_content = """<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 128 128" width="128" height="128">
  <defs>
    <linearGradient id="bg" x1="0%" y1="0%" x2="100%" y2="100%">
      <stop offset="0%" stop-color="#1C1C26"/>
      <stop offset="100%" stop-color="#101016"/>
    </linearGradient>
  </defs>
  <rect x="4" y="4" width="120" height="120" rx="26" fill="url(#bg)" stroke="#D4AF37" stroke-width="4"/>
  <path d="M64 92 L38 62 L54 62 L54 36 L74 36 L74 62 L90 62 Z" fill="#D4AF37"/>
</svg>
"""
(out_dir / "icon.svg").write_text(svg_content, encoding="utf-8")
print("Generated icon.svg")
