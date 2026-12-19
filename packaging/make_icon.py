"""Draw the app icon (Big Sur style rounded square with a crank) and save it as .icns."""
import os
import subprocess
import sys
import tempfile

from PySide6.QtCore import QPointF, QRectF, Qt
from PySide6.QtGui import QColor, QGuiApplication, QImage, QLinearGradient, QPainter, QPen


def draw(size):
    img = QImage(size, size, QImage.Format_ARGB32)
    img.fill(Qt.transparent)
    p = QPainter(img)
    p.setRenderHint(QPainter.Antialiasing)
    s = size / 1024
    body = QRectF(100 * s, 100 * s, 824 * s, 824 * s)  # Big Sur grid: 824 px tile, 100 px margin
    g = QLinearGradient(body.topLeft(), body.bottomLeft())
    g.setColorAt(0, QColor("#3A9BFF"))
    g.setColorAt(1, QColor("#0062CC"))
    p.setPen(Qt.NoPen)
    p.setBrush(QColor(0, 0, 0, 60))
    p.drawRoundedRect(body.translated(0, 10 * s), 185 * s, 185 * s)
    p.setBrush(g)
    p.drawRoundedRect(body, 185 * s, 185 * s)
    c = QPointF(512 * s, 512 * s)
    white = QColor("#FFFFFF")
    p.setPen(QPen(QColor(255, 255, 255, 90), 26 * s, Qt.SolidLine, Qt.RoundCap))
    p.setBrush(Qt.NoBrush)
    p.drawEllipse(c, 270 * s, 270 * s)  # the circle the pedal travels
    p.setPen(QPen(white, 56 * s, Qt.SolidLine, Qt.RoundCap))
    end = QPointF(c.x() + 190 * s, c.y() - 190 * s)
    p.drawLine(c, end)  # crank arm
    p.setPen(Qt.NoPen)
    p.setBrush(white)
    p.drawEllipse(c, 70 * s, 70 * s)  # spindle
    p.drawRoundedRect(QRectF(end.x() - 80 * s, end.y() - 30 * s, 160 * s, 60 * s), 26 * s, 26 * s)  # pedal
    p.end()
    return img


def main(out):
    QGuiApplication.instance() or QGuiApplication(["icon", "-platform", "offscreen"])
    with tempfile.TemporaryDirectory() as tmp:
        iconset = os.path.join(tmp, "CrankTester.iconset")
        os.mkdir(iconset)
        for base in (16, 32, 128, 256, 512):
            draw(base).save(os.path.join(iconset, f"icon_{base}x{base}.png"))
            draw(base * 2).save(os.path.join(iconset, f"icon_{base}x{base}@2x.png"))
        subprocess.run(["iconutil", "-c", "icns", iconset, "-o", out], check=True)
    print("icon:", out)


if __name__ == "__main__":
    main(sys.argv[1] if len(sys.argv) > 1 else "CrankTester.icns")
