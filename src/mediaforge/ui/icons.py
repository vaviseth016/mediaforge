"""Windows 11 Fluent monochromatic professional vector icons for PySide6."""

from __future__ import annotations

import logging
from typing import Any

from PySide6.QtCore import QByteArray, Qt
from PySide6.QtGui import QIcon, QPainter, QPixmap
from PySide6.QtSvg import QSvgRenderer
from PySide6.QtWidgets import QApplication

logger = logging.getLogger(__name__)

# Primary Phosphor icon mappings for a unified, professional iconography system
_PHOSPHOR_MAPPING: dict[str, str] = {
    "intake": "ph.download-simple",
    "queue": "ph.queue",
    "history": "ph.clock-counter-clockwise",
    "sites": "ph.globe-simple",
    "sources": "ph.broadcast",
    "settings": "ph.gear-six",
    "about": "ph.info",
    "paste": "ph.link-simple",
    "search": "ph.magnifying-glass",
    "folder": "ph.folder-simple",
    "play": "ph.play",
    "pause": "ph.pause",
    "cancel": "ph.x",
    "clear": "ph.trash-simple",
    "check": "ph.check",
    "refresh": "ph.arrows-clockwise",
    "back": "ph.arrow-left",
    "music": "ph.music-notes-fill",
    "video": "ph.film-strip",
    "file": "ph.file",
    "sliders": "ph.sliders-horizontal",
    "lock": "ph.lock-key",
    "network": "ph.wifi-high",
    "warning": "ph.warning-circle",
    "apple": "ph.apple-logo",
    "chevron-right": "ph.caret-right",
    "image": "ph.image",
    "photo": "ph.image",
}

# Clean monochrome SVG fallback paths (used only if qtawesome / icon fonts are unavailable)
_VECTOR_FALLBACKS: dict[str, str] = {
    "intake": (
        '<path d="M12 4v11m0 0l-4-4m4 4l4-4" stroke="{color}" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"/>'
        '<path d="M5 19h14" stroke="{color}" stroke-width="2" stroke-linecap="round"/>'
    ),
    "queue": (
        '<path d="M4 6h16M4 11h11M4 16h11" stroke="{color}" stroke-width="2" stroke-linecap="round"/>'
        '<polygon points="17 12 21 14 17 16" fill="{color}"/>'
    ),
    "history": (
        '<circle cx="12" cy="12" r="8" stroke="{color}" stroke-width="2"/>'
        '<polyline points="12 7.5 12 12 15.5 14" stroke="{color}" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"/>'
    ),
    "sites": (
        '<circle cx="12" cy="12" r="8" stroke="{color}" stroke-width="2"/>'
        '<ellipse cx="12" cy="12" rx="3.5" ry="8" stroke="{color}" stroke-width="1.6"/>'
        '<line x1="4" y1="12" x2="20" y2="12" stroke="{color}" stroke-width="1.6" stroke-linecap="round"/>'
    ),
    "sources": (
        '<circle cx="12" cy="13" r="2.5" fill="{color}"/>'
        '<path d="M7.7 8.7a6.2 6.2 0 0 1 8.6 0M5 6a10 10 0 0 1 14 0" stroke="{color}" stroke-width="1.8" stroke-linecap="round"/>'
        '<line x1="12" y1="15.5" x2="12" y2="20" stroke="{color}" stroke-width="2" stroke-linecap="round"/>'
    ),
    "settings": (
        '<circle cx="12" cy="12" r="3" stroke="{color}" stroke-width="2"/>'
        '<path d="M12 4.2v2.2m0 11.2v2.2m7.8-7.8h-2.2m-11.2 0H4.4m13.3-5.5l-1.6 1.6m-8.2 8.2l-1.6 1.6m0-11.4l1.6 1.6m8.2 8.2l1.6 1.6" stroke="{color}" stroke-width="2" stroke-linecap="round"/>'
    ),
    "about": (
        '<circle cx="12" cy="12" r="8" stroke="{color}" stroke-width="2"/>'
        '<line x1="12" y1="11" x2="12" y2="16" stroke="{color}" stroke-width="2" stroke-linecap="round"/>'
        '<circle cx="12" cy="8" r="1.2" fill="{color}"/>'
    ),
    "paste": (
        '<path d="M15 4h2a2 2 0 0 1 2 2v13a2 2 0 0 1-2 2H7a2 2 0 0 1-2-2V6a2 2 0 0 1 2-2h2" stroke="{color}" stroke-width="1.8"/>'
        '<rect x="9" y="2.5" width="6" height="3.5" rx="1" fill="{color}"/>'
    ),
    "search": (
        '<circle cx="10.5" cy="10.5" r="6" stroke="{color}" stroke-width="2"/>'
        '<line x1="15" y1="15" x2="20" y2="20" stroke="{color}" stroke-width="2" stroke-linecap="round"/>'
    ),
    "refresh": (
        '<path d="M4 12a8 8 0 0 1 14.9-4M20 12a8 8 0 0 1-14.9 4" stroke="{color}" stroke-width="2" stroke-linecap="round"/>'
        '<polyline points="19 4 19 8 15 8" stroke="{color}" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"/>'
        '<polyline points="5 20 5 16 9 16" stroke="{color}" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"/>'
    ),
    "clear": (
        '<path d="M4 7h16M9 7V4h6v3M6 7l1 13h10l1-13" stroke="{color}" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"/>'
    ),
    "chevron-right": (
        '<polyline points="9 6 15 12 9 18" stroke="{color}" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"/>'
    ),
    "video": (
        '<rect x="2" y="4" width="20" height="16" rx="2" stroke="{color}" stroke-width="2"/>'
        '<line x1="2" y1="8" x2="22" y2="8" stroke="{color}" stroke-width="1.5"/>'
        '<line x1="2" y1="16" x2="22" y2="16" stroke="{color}" stroke-width="1.5"/>'
    ),
    "image": (
        '<rect x="3" y="3" width="18" height="18" rx="2" stroke="{color}" stroke-width="2"/>'
        '<circle cx="8.5" cy="8.5" r="1.5" fill="{color}"/>'
        '<polyline points="21 15 16 10 5 21" stroke="{color}" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"/>'
    ),
    "photo": (
        '<rect x="3" y="3" width="18" height="18" rx="2" stroke="{color}" stroke-width="2"/>'
        '<circle cx="8.5" cy="8.5" r="1.5" fill="{color}"/>'
        '<polyline points="21 15 16 10 5 21" stroke="{color}" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"/>'
    ),
}

_CACHED_ICONS: dict[tuple[Any, ...], QIcon] = {}


def _get_theme_palette(on_pill: bool = False) -> tuple[str, str, str]:
    """Return (off_color, hover_color, on_color) for current application theme.

    When on_pill=True (sidebar navigation items on an accent pill, active tabs, primary buttons),
    the active/on color is icon_on_accent so it contrasts with the solid pill.
    When on_pill=False, the active/on color is the theme accent.
    """
    from mediaforge.ui.theme import get_resolved_colors

    c = get_resolved_colors()
    if on_pill:
        return c.muted, c.text, c.icon_on_accent
    return c.muted, c.text, c.accent


def get_sf_icon(
    name: str,
    color_hex: str = "",
    size: int = 18,
    on_pill: bool = False,
    on_accent: bool = False,
    for_menu: bool = False,
) -> QIcon:
    """Return a unified, professional monochrome vector icon as a QIcon.

    Renders via QtAwesome Phosphor icons with automatic stateful coloring.
    Active/selected tabs, rows, and controls use theme's icon_on_accent token
    to match the text color on accent selection.
    When for_menu=True, configures active state for context menus.
    """
    app = QApplication.instance()
    if app is None:
        return QIcon()

    from mediaforge.ui.theme import get_resolved_colors

    c = get_resolved_colors()
    if on_accent and not color_hex:
        color_hex = c.icon_on_accent

    resolved = str(app.property("resolvedTheme") or "light").lower()
    cache_key = (name, size, resolved, color_hex, on_pill, on_accent, for_menu)
    if cache_key in _CACHED_ICONS:
        return _CACHED_ICONS[cache_key]

    default_off, hover_color, on_color = _get_theme_palette(on_pill=on_pill)
    if for_menu:
        off_color = color_hex if color_hex else c.text
        active_color = color_hex if color_hex else c.icon_on_accent
        selected_color = color_hex if color_hex else c.icon_on_accent
    else:
        off_color = color_hex if color_hex else default_off
        active_color = color_hex if color_hex else hover_color
        selected_color = color_hex if (color_hex and not on_pill) else c.icon_on_accent

    glyph_name = _PHOSPHOR_MAPPING.get(name) or (name if name.startswith("ph.") else None)
    if glyph_name:
        try:
            import qtawesome as qta

            icon = qta.icon(
                glyph_name,
                color=off_color,
                color_off=off_color,
                color_off_active=active_color,
                color_off_selected=selected_color,
                color_on=selected_color,
                color_on_active=selected_color,
                color_on_selected=selected_color,
                color_active=active_color,
                color_selected=selected_color,
            )
            if not icon.isNull():
                _CACHED_ICONS[cache_key] = icon
                return icon
        except Exception:
            logger.debug("Failed to render qtawesome icon for %s, falling back to vector SVG", name)

    icon = _render_svg_fallback(name, off_color, selected_color, size, for_menu=for_menu)
    _CACHED_ICONS[cache_key] = icon
    return icon


def get_nav_icon(name: str, size: int = 18) -> QIcon:
    """Return stateful icon for sidebar navigation (accent-colored on selection)."""
    return get_sf_icon(name, size=size, on_pill=True)


def get_menu_icon(name: str, size: int = 14) -> QIcon:
    """Return an icon specifically styled for context menus (matching text color on selection)."""
    return get_sf_icon(name, size=size, for_menu=True)


def _render_svg_fallback(
    name: str, off_color: str, on_color: str, size: int, for_menu: bool = False
) -> QIcon:
    snippet = _VECTOR_FALLBACKS.get(name)
    if not snippet:
        return QIcon()

    def make_pixmap(color: str) -> QPixmap:
        render_size = max(64, size * 3)
        inner = snippet.replace("{color}", color)
        svg_content = f"""<svg xmlns="http://www.w3.org/2000/svg" width="{render_size}" height="{render_size}" viewBox="0 0 24 24" fill="none">
{inner}
</svg>"""
        renderer = QSvgRenderer(QByteArray(svg_content.encode("utf-8")))
        pixmap = QPixmap(render_size, render_size)
        pixmap.fill(Qt.GlobalColor.transparent)
        painter = QPainter(pixmap)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        painter.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform, True)
        renderer.render(painter)
        painter.end()
        return pixmap.scaled(
            size,
            size,
            Qt.AspectRatioMode.KeepAspectRatio,
            Qt.TransformationMode.SmoothTransformation,
        )

    icon = QIcon()
    pix_off = make_pixmap(off_color)
    pix_on = make_pixmap(on_color)
    icon.addPixmap(pix_off, QIcon.Mode.Normal, QIcon.State.Off)
    icon.addPixmap(pix_on, QIcon.Mode.Normal, QIcon.State.On)
    icon.addPixmap(pix_on, QIcon.Mode.Selected, QIcon.State.On)
    icon.addPixmap(pix_on, QIcon.Mode.Selected, QIcon.State.Off)
    icon.addPixmap(pix_on, QIcon.Mode.Active, QIcon.State.On)
    if for_menu:
        icon.addPixmap(pix_on, QIcon.Mode.Active, QIcon.State.Off)
    return icon


def clear_icon_cache() -> None:
    """Clear cached icons (e.g. after theme change)."""
    _CACHED_ICONS.clear()


def get_sf_pixmap(name: str, size: int = 18, color_hex: str = "") -> QPixmap:
    """Return a razor-sharp, properly centered, High-DPI rendered QPixmap for an icon name."""
    icon = get_sf_icon(name, color_hex=color_hex, size=size)
    app = QApplication.instance()
    dpr = app.devicePixelRatio() if app else 1.0
    phys_size = max(1, int(size * dpr))
    pix = QPixmap(phys_size, phys_size)
    pix.setDevicePixelRatio(dpr)
    pix.fill(Qt.GlobalColor.transparent)
    if icon.isNull():
        return pix
    painter = QPainter(pix)
    painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
    painter.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform, True)
    icon.paint(painter, 0, 0, size, size)
    painter.end()
    return pix


__all__ = [
    "get_sf_icon",
    "get_nav_icon",
    "get_menu_icon",
    "get_sf_pixmap",
    "clear_icon_cache",
]
