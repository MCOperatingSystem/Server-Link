"""Dark mode for a Qt app on every desktop, not only KDE.

On GNOME and others Qt often says "light" (or nothing) even when the computer is set to dark, so
the desktop itself is asked first, and Qt only where its answer comes from the desktop."""
import os
import subprocess
import sys

from PyQt6.QtCore import Qt
from PyQt6.QtGui import QColor, QPalette
from PyQt6.QtWidgets import QApplication


def _ask(*command):
    try:
        r = subprocess.run(command, capture_output=True, text=True, timeout=4)
        return r.stdout.strip() if r.returncode == 0 else ""
    except (OSError, subprocess.SubprocessError):
        return ""


def system_color_scheme():
    """"dark", "light" or None (the computer has no preference)."""
    hint = QApplication.styleHints().colorScheme()
    if hint == Qt.ColorScheme.Dark:
        return "dark"
    qt_knows = not sys.platform.startswith("linux")
    if not qt_knows:
        # the desktop portal (GNOME, KDE, Xfce, Cinnamon...): 1 = dark, 2 = light, 0 = no preference
        answer = _ask("gdbus", "call", "--session", "--timeout", "2",
                      "--dest", "org.freedesktop.portal.Desktop",
                      "--object-path", "/org/freedesktop/portal/desktop",
                      "--method", "org.freedesktop.portal.Settings.Read",
                      "org.freedesktop.appearance", "color-scheme").rstrip(",)>")
        if answer.endswith("uint32 1"):
            return "dark"
        if answer.endswith("uint32 2"):
            return "light"
        desktop = os.environ.get("XDG_CURRENT_DESKTOP", "").lower()
        qt_knows = "kde" in desktop or "lxqt" in desktop
    if qt_knows:
        return "light" if hint == Qt.ColorScheme.Light else None
    # no portal: the setting itself
    answer = _ask("gsettings", "get", "org.gnome.desktop.interface", "color-scheme")
    if "dark" in answer:
        return "dark"
    if "light" in answer:
        return "light"
    if "dark" in _ask("gsettings", "get", "org.gnome.desktop.interface", "gtk-theme").lower():
        return "dark"
    return None


def is_dark(app):
    return app.palette().color(QPalette.ColorRole.Window).lightness() < 128


def apply_color_scheme(app):
    """Call right after making the QApplication. Dark like the rest of MC OS unless the computer
    asks for light. A theme that is dark already is left alone. MCOS_THEME=light or dark
    decides it by hand."""
    wanted = os.environ.get("MCOS_THEME") or system_color_scheme() or "dark"
    if wanted != "dark" or is_dark(app):
        return
    if hasattr(app.styleHints(), "setColorScheme"):  # Qt 6.8+: web pages in the app follow this
        app.styleHints().setColorScheme(Qt.ColorScheme.Dark)
    app.setStyle("Fusion")
    p, role = QPalette(), QPalette.ColorRole
    for r, color in ((role.Window, "#2d2d30"), (role.WindowText, "#ebebeb"),
                     (role.Base, "#1e1e20"), (role.AlternateBase, "#2d2d30"),
                     (role.ToolTipBase, "#1e1e20"), (role.ToolTipText, "#ebebeb"),
                     (role.Text, "#ebebeb"), (role.Button, "#3a3a3e"), (role.ButtonText, "#ebebeb"),
                     (role.BrightText, "#ff5050"), (role.Link, "#5aa0ff"),
                     (role.Highlight, "#2678d2"), (role.HighlightedText, "#ffffff"),
                     (role.PlaceholderText, "#96969b"), (role.Light, "#505055"),
                     (role.Midlight, "#414146"), (role.Mid, "#6e6e73"), (role.Dark, "#19191b"),
                     (role.Shadow, "#000000")):
        p.setColor(r, QColor(color))
    for r in (role.WindowText, role.Text, role.ButtonText):
        p.setColor(QPalette.ColorGroup.Disabled, r, QColor("#78787d"))
    app.setPalette(p)
