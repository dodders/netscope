"""Light / dark / follow-the-system theming, remembered between runs."""
from __future__ import annotations

from PySide6.QtCore import QSettings
from PySide6.QtGui import QColor, QPalette
from PySide6.QtWidgets import QApplication, QStyleFactory

THEMES = ("System", "Light", "Dark")

# window, base, alternate base, button, text, disabled text, highlight
_COLORS = {
    "Light": ("#efefef", "#ffffff", "#f7f7f7", "#efefef", "#1a1a1a", "#9a9a9a", "#2f6fbd"),
    "Dark": ("#2b2b2b", "#1f1f1f", "#262626", "#353535", "#e6e6e6", "#777777", "#3d7ec9"),
}

_system_style = ""  # the style Qt picked at startup, so "System" can go back to it


def _palette(name: str) -> QPalette:
    window, base, alt, button, text, disabled, highlight = map(QColor, _COLORS[name])
    pal = QPalette(button, window)  # derives the bevel and border shades
    R = QPalette.ColorRole
    for role, color in ((R.Window, window), (R.Base, base), (R.AlternateBase, alt),
                        (R.Button, button), (R.ToolTipBase, base), (R.Highlight, highlight),
                        (R.HighlightedText, QColor("#ffffff")), (R.WindowText, text),
                        (R.Text, text), (R.ButtonText, text), (R.ToolTipText, text),
                        (R.PlaceholderText, disabled)):
        pal.setColor(role, color)
    for role in (R.WindowText, R.Text, R.ButtonText):
        pal.setColor(QPalette.ColorGroup.Disabled, role, disabled)
    return pal


def apply_theme(name: str) -> None:
    global _system_style
    app = QApplication.instance()
    _system_style = _system_style or app.style().name()
    if name in _COLORS:
        app.setStyle(QStyleFactory.create("Fusion"))  # native styles may ignore palettes
        app.setPalette(_palette(name))
    else:
        app.setStyle(QStyleFactory.create(_system_style))
        app.setPalette(QPalette())  # drop our override


def load_theme() -> str:
    name = QSettings("netscope", "netscope").value("theme", "System")
    return name if name in THEMES else "System"


def save_theme(name: str) -> None:
    QSettings("netscope", "netscope").setValue("theme", name)
