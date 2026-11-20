"""Application colour themes and style-sheet generation — 4-Theme System.

Themes:
    light          — Professional modern light interface
    dark           — Professional modern dark interface
    windows_light  — Windows 11 Fluent-inspired light interface
    windows_dark   — Windows 11 Fluent-inspired dark interface

Theme selection flows:
    Settings.theme  →  apply_theme(app, pref)
                    →  resolve_theme(pref, app) → (name, ThemeColors)
                    →  QPalette + app.setStyleSheet(...)
                    →  app.setProperty("resolvedTheme", name)
"""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
import sys

from PySide6.QtCore import QEvent, QObject, Qt
from PySide6.QtGui import QColor, QFont, QFontDatabase, QPalette
from PySide6.QtWidgets import QApplication, QDialog


@dataclass(frozen=True, slots=True)
class ThemeColors:
    """Semantic colour tokens used by the application style sheet.

    All components MUST reference these tokens — never hard-code colours.
    """

    # ── Surface Hierarchy ──────────────────────────────────────────────────
    window: str           # App root / outermost background
    surface: str          # Cards, inputs, primary controls
    raised: str           # Elevated items (hover fill, alternate rows)
    surface_elevated: str # Dialogs, modals, flyout containers
    sidebar: str          # Navigation sidebar background

    # ── Typography ─────────────────────────────────────────────────────────
    text: str             # Primary text
    muted: str            # Secondary / muted text
    text_disabled: str    # Disabled-state text

    # ── Borders ────────────────────────────────────────────────────────────
    border: str           # Default border
    border_strong: str    # Stronger border (focus-adjacent, Win themes)

    # ── Accent ─────────────────────────────────────────────────────────────
    accent: str           # Primary accent / highlight colour
    accent_hover: str     # Accent on hover
    accent_text: str      # Text on top of accent background
    icon_on_accent: str   # Icon colour when rendered on an accent background
    selection: str        # Selection / highlight background

    # ── Semantic Status ────────────────────────────────────────────────────
    success: str          # Success foreground
    success_bg: str       # Success pill / badge background (alpha)
    success_border: str   # Success pill / badge border (alpha)
    warning: str          # Warning foreground
    warning_bg: str
    warning_border: str
    danger: str           # Danger / error foreground
    danger_bg: str
    danger_border: str
    danger_hover_bg: str  # Danger button hover background
    info: str             # Info foreground
    info_bg: str
    info_border: str

    # ── Data & Interaction ─────────────────────────────────────────────────
    table_row_hover: str  # Table row hover fill (was missing)

    # ── Icon ───────────────────────────────────────────────────────────────
    # icon_on_accent defined above; neutral icons follow c.text / c.muted

    # ── Elevation / Shadow ─────────────────────────────────────────────────
    shadow_sm: str        # box-shadow string for cards (light level)
    shadow_md: str        # box-shadow string for dialogs / elevated panels

    # ── Legacy / Header LCD ────────────────────────────────────────────────
    header_lcd: str
    header_lcd_border: str


# ═══════════════════════════════════════════════════════════════════════════
# THEME 1 — Light
# Professional modern light interface. Clean, neutral, high readability.
# ═══════════════════════════════════════════════════════════════════════════
LIGHT = ThemeColors(
    window="#f3f3f3",
    surface="#ffffff",
    raised="#f5f5f5",
    surface_elevated="#ffffff",
    sidebar="#f3f3f3",

    text="#1b1b1b",
    muted="#5d5d5d",
    text_disabled="#adadad",

    border="#e0e0e0",
    border_strong="#c0c0c0",

    accent="#0078d4",
    accent_hover="#1084d9",
    accent_text="#ffffff",
    icon_on_accent="#ffffff",
    selection="#0078d4",

    success="#107c10",
    success_bg="rgba(16, 124, 16, 0.08)",
    success_border="rgba(16, 124, 16, 0.28)",
    warning="#895000",
    warning_bg="rgba(137, 80, 0, 0.08)",
    warning_border="rgba(137, 80, 0, 0.28)",
    danger="#c42b1c",
    danger_bg="rgba(196, 43, 28, 0.08)",
    danger_border="rgba(196, 43, 28, 0.28)",
    danger_hover_bg="rgba(196, 43, 28, 0.10)",
    info="#0078d4",
    info_bg="rgba(0, 120, 212, 0.08)",
    info_border="rgba(0, 120, 212, 0.28)",

    table_row_hover="#f0f6fd",

    shadow_sm="0 1px 3px rgba(0,0,0,0.08)",
    shadow_md="0 4px 12px rgba(0,0,0,0.12)",

    header_lcd="#ffffff",
    header_lcd_border="#e0e0e0",
)

# ═══════════════════════════════════════════════════════════════════════════
# THEME 2 — Dark
# Professional modern dark interface. Deep neutral surfaces, clear hierarchy.
# ═══════════════════════════════════════════════════════════════════════════
DARK = ThemeColors(
    window="#202020",
    surface="#2b2b2b",
    raised="#323232",
    surface_elevated="#2f2f2f",
    sidebar="#1c1c1c",

    text="#f3f3f3",
    muted="#9d9d9d",
    text_disabled="#5a5a5a",

    border="#383838",
    border_strong="#505050",

    accent="#60cdff",
    accent_hover="#75d4ff",
    accent_text="#000000",
    icon_on_accent="#000000",
    selection="#60cdff",

    success="#6ccb5f",
    success_bg="rgba(108, 203, 95, 0.12)",
    success_border="rgba(108, 203, 95, 0.28)",
    warning="#fce100",
    warning_bg="rgba(252, 225, 0, 0.12)",
    warning_border="rgba(252, 225, 0, 0.28)",
    danger="#ff99a4",
    danger_bg="rgba(255, 153, 164, 0.12)",
    danger_border="rgba(255, 153, 164, 0.28)",
    danger_hover_bg="rgba(255, 153, 164, 0.18)",
    info="#60cdff",
    info_bg="rgba(96, 205, 255, 0.12)",
    info_border="rgba(96, 205, 255, 0.28)",

    table_row_hover="#2e2e2e",

    shadow_sm="0 1px 3px rgba(0,0,0,0.30)",
    shadow_md="0 4px 16px rgba(0,0,0,0.50)",

    header_lcd="#262626",
    header_lcd_border="#383838",
)

# ═══════════════════════════════════════════════════════════════════════════
# THEME 3 — Windows Light
# Modern Windows 11 Fluent-inspired light interface.
# Fluent surfaces, rounded controls, soft depth, clear interaction states.
# ═══════════════════════════════════════════════════════════════════════════
WINDOWS_LIGHT = ThemeColors(
    window="#f0f0f0",
    surface="#fafafa",
    raised="#f2f2f2",
    surface_elevated="#ffffff",
    sidebar="#e8e8e8",

    text="#1a1a1a",
    muted="#636363",
    text_disabled="#ababab",

    border="#d9d9d9",
    border_strong="#b0b0b0",

    accent="#0067c0",
    accent_hover="#1074cc",
    accent_text="#ffffff",
    icon_on_accent="#ffffff",
    selection="#0067c0",

    success="#0f7b0f",
    success_bg="rgba(15, 123, 15, 0.08)",
    success_border="rgba(15, 123, 15, 0.26)",
    warning="#8a5000",
    warning_bg="rgba(138, 80, 0, 0.08)",
    warning_border="rgba(138, 80, 0, 0.26)",
    danger="#c42b1c",
    danger_bg="rgba(196, 43, 28, 0.08)",
    danger_border="rgba(196, 43, 28, 0.26)",
    danger_hover_bg="rgba(196, 43, 28, 0.12)",
    info="#0067c0",
    info_bg="rgba(0, 103, 192, 0.08)",
    info_border="rgba(0, 103, 192, 0.26)",

    table_row_hover="#edf4fb",

    shadow_sm="0 2px 4px rgba(0,0,0,0.10), 0 0 1px rgba(0,0,0,0.06)",
    shadow_md="0 8px 20px rgba(0,0,0,0.14), 0 0 2px rgba(0,0,0,0.08)",

    header_lcd="#ffffff",
    header_lcd_border="#d9d9d9",
)

# ═══════════════════════════════════════════════════════════════════════════
# THEME 4 — Windows Dark
# Modern Windows 11 Fluent-inspired dark interface.
# Dark Fluent surfaces, subtle elevation, strong focus visibility.
# ═══════════════════════════════════════════════════════════════════════════
WINDOWS_DARK = ThemeColors(
    window="#1c1c1c",
    surface="#272727",
    raised="#303030",
    surface_elevated="#2c2c2c",
    sidebar="#1a1a1a",

    text="#f5f5f5",
    muted="#9a9a9a",
    text_disabled="#555555",

    border="#3a3a3a",
    border_strong="#545454",

    accent="#60cdff",
    accent_hover="#78d6ff",
    accent_text="#000000",
    icon_on_accent="#000000",
    selection="#60cdff",

    success="#6ccb5f",
    success_bg="rgba(108, 203, 95, 0.12)",
    success_border="rgba(108, 203, 95, 0.30)",
    warning="#fce100",
    warning_bg="rgba(252, 225, 0, 0.12)",
    warning_border="rgba(252, 225, 0, 0.30)",
    danger="#ff99a4",
    danger_bg="rgba(255, 153, 164, 0.12)",
    danger_border="rgba(255, 153, 164, 0.30)",
    danger_hover_bg="rgba(255, 153, 164, 0.20)",
    info="#60cdff",
    info_bg="rgba(96, 205, 255, 0.12)",
    info_border="rgba(96, 205, 255, 0.30)",

    table_row_hover="#2c2c2c",

    shadow_sm="0 2px 6px rgba(0,0,0,0.40)",
    shadow_md="0 8px 24px rgba(0,0,0,0.60)",

    header_lcd="#252525",
    header_lcd_border="#3a3a3a",
)

# Backward-compatibility aliases (keep so nothing that imports them breaks)
FLUENT_CRIMSON = DARK
TITANIUM_GOLD = DARK
APPLE_MUSIC = DARK
KHMER_ROYAL = DARK

# Map of all available theme names → ThemeColors
ALL_THEMES: dict[str, ThemeColors] = {
    "light": LIGHT,
    "dark": DARK,
    "windows_light": WINDOWS_LIGHT,
    "windows_dark": WINDOWS_DARK,
}

# Human-readable display labels for Settings UI — exactly 4 selectable themes
THEME_DISPLAY_NAMES: dict[str, str] = {
    "light": "Light",
    "dark": "Dark",
    "windows_light": "Windows Light",
    "windows_dark": "Windows Dark",
}

_FONT_FAMILIES: tuple[str, ...] | None = None


def configure_application_font(app: QApplication) -> tuple[str, ...]:
    """Load bundled UI fonts once and install a deterministic, hinted primary font."""

    global _FONT_FAMILIES
    if _FONT_FAMILIES is None:
        candidates = [
            (Path(sys._MEIPASS) / "mediaforge" / "resources" / "fonts")
            if hasattr(sys, "_MEIPASS")
            else None,
            Path(sys.executable).resolve().parent / "_internal" / "mediaforge" / "resources" / "fonts",
            Path(__file__).resolve().parent.parent / "resources" / "fonts",
        ]
        font_root = next((p for p in candidates if p is not None and p.is_dir()), Path(__file__).resolve().parent.parent / "resources" / "fonts")
        loaded: list[str] = []
        for filename in (
            "InterVariable.ttf",
            "NotoSansKhmer.ttf",
            "KantumruyPro.ttf",
        ):
            font_path = font_root / filename
            if font_path.is_file():
                font_id = QFontDatabase.addApplicationFont(str(font_path))
                if font_id >= 0:
                    loaded.extend(QFontDatabase.applicationFontFamilies(font_id))
        system_fams = QFontDatabase.families()
        for candidate in (
            "Segoe UI Variable Text",
            "Segoe UI Variable",
            "Segoe UI",
            "Inter",
            "Noto Sans Khmer",
            "Kantumruy Pro",
            "Khmer OS Battambang",
            "Khmer OS Siemreap",
            "Leelawadee UI",
        ):
            if candidate in system_fams:
                loaded.append(candidate)
        _FONT_FAMILIES = tuple(dict.fromkeys(loaded))

    primary = _primary_font(_FONT_FAMILIES)
    font = QFont(primary)
    font.setPointSizeF(10.0)
    font.setStyleStrategy(QFont.StyleStrategy.PreferAntialias | QFont.StyleStrategy.PreferQuality)
    font.setHintingPreference(QFont.HintingPreference.PreferFullHinting)
    app.setFont(font)
    app.setProperty("mediaforgeFontFamilies", _FONT_FAMILIES)
    return _FONT_FAMILIES


def resolve_theme(preference: str, app: QApplication) -> tuple[str, ThemeColors]:
    """Resolve a theme preference string into a concrete (name, ThemeColors) pair.

    Valid preferences:
        "light"         → professional light
        "dark"          → professional dark
        "windows_light" → Windows 11 Fluent light
        "windows_dark"  → Windows 11 Fluent dark

    Legacy compatibility:
        "system"        → auto-detect from Windows color scheme (migrated on save)
    """
    normalized = preference.lower().strip().replace("-", "_").replace(" ", "_")

    if normalized == "system":
        # Legacy backward compatibility — resolve once, then persist concrete choice
        scheme = app.styleHints().colorScheme()
        if scheme == Qt.ColorScheme.Dark:
            normalized = "windows_dark"
        else:
            normalized = "windows_light"

    resolved = ALL_THEMES.get(normalized)
    if resolved is None:
        # Fallback to light on unknown value
        normalized = "light"
        resolved = LIGHT

    return normalized, resolved


class _DialogThemeEventFilter(QObject):
    """Automatically sync native Windows dark/light titlebars whenever any QDialog/QMessageBox shows."""

    def eventFilter(self, watched: QObject, event: QEvent) -> bool:
        if event.type() == QEvent.Type.Show and isinstance(watched, QDialog):
            try:
                from mediaforge.ui.backdrop import apply_window_titlebar_theme

                app = QApplication.instance()
                resolved = str((app.property("resolvedTheme") if app else "") or "light").lower()
                apply_window_titlebar_theme(watched, dark=resolved in ("dark", "windows_dark"))
            except Exception:
                pass
        return False


def _ensure_dialog_theme_filter(app: QApplication) -> None:
    if getattr(app, "_mediaforge_dialog_theme_filter", None) is not None:
        return
    flt = _DialogThemeEventFilter(app)
    app.installEventFilter(flt)
    app._mediaforge_dialog_theme_filter = flt  # type: ignore[attr-defined]


def apply_theme(app: QApplication, preference: str) -> str:
    """Apply a complete palette and style sheet globally; return the resolved theme name."""

    families = configure_application_font(app)
    primary = _primary_font(families)
    resolved_name, colors = resolve_theme(preference, app)

    # ── Qt Palette ──────────────────────────────────────────────────────────
    palette = QPalette()
    palette.setColor(QPalette.ColorRole.Window, QColor(colors.window))
    palette.setColor(QPalette.ColorRole.WindowText, QColor(colors.text))
    palette.setColor(QPalette.ColorRole.Base, QColor(colors.surface))
    palette.setColor(QPalette.ColorRole.AlternateBase, QColor(colors.raised))
    palette.setColor(QPalette.ColorRole.Text, QColor(colors.text))
    palette.setColor(QPalette.ColorRole.Button, QColor(colors.surface))
    palette.setColor(QPalette.ColorRole.ButtonText, QColor(colors.text))
    palette.setColor(QPalette.ColorRole.Highlight, QColor(colors.accent))
    palette.setColor(QPalette.ColorRole.HighlightedText, QColor(colors.accent_text))
    palette.setColor(QPalette.ColorRole.PlaceholderText, QColor(colors.muted))
    palette.setColor(QPalette.ColorGroup.Disabled, QPalette.ColorRole.Text, QColor(colors.text_disabled))
    palette.setColor(QPalette.ColorGroup.Disabled, QPalette.ColorRole.WindowText, QColor(colors.text_disabled))
    palette.setColor(QPalette.ColorGroup.Disabled, QPalette.ColorRole.ButtonText, QColor(colors.text_disabled))
    app.setPalette(palette)

    # ── Style Sheet ─────────────────────────────────────────────────────────
    app.setStyleSheet(_style_sheet(colors, primary, resolved_name))
    app.setProperty("resolvedTheme", resolved_name)
    app.setProperty("resolvedColors", colors)  # available for widgets like StatusBadge

    # ── Post-apply hooks ────────────────────────────────────────────────────
    try:
        from mediaforge.ui.backdrop import apply_window_titlebar_theme, enable_mica_backdrop
        from mediaforge.ui.icons import clear_icon_cache

        _ensure_dialog_theme_filter(app)
        clear_icon_cache()
        is_dark = resolved_name in ("dark", "windows_dark")
        for widget in app.topLevelWidgets():
            if hasattr(widget, "refresh_icons"):
                widget.refresh_icons()
            if not widget.isWindow():
                continue
            if bool(widget.windowFlags() & Qt.WindowType.FramelessWindowHint):
                continue
            if isinstance(widget, QDialog):
                apply_window_titlebar_theme(widget, dark=is_dark)
            else:
                enable_mica_backdrop(widget, dark=is_dark)
    except Exception:
        pass

    return resolved_name


def is_dark_theme(resolved_name: str) -> bool:
    """Return True if the resolved theme name is a dark variant."""
    return resolved_name in ("dark", "windows_dark")


def is_windows_theme(resolved_name: str) -> bool:
    """Return True if the resolved theme name is a Windows-inspired variant."""
    return resolved_name in ("windows_light", "windows_dark")


def get_resolved_colors(app: QApplication | None = None) -> ThemeColors:
    """Return the currently active ThemeColors, falling back to LIGHT."""
    target = app or QApplication.instance()
    if target:
        colors = target.property("resolvedColors")
        if isinstance(colors, ThemeColors):
            return colors
    return LIGHT


def _primary_font(families: tuple[str, ...]) -> str:
    for candidate in ("Segoe UI Variable Text", "Segoe UI Variable", "Segoe UI", "Inter", "Inter Variable"):
        if candidate in families:
            return candidate
    return "Segoe UI"


def _style_sheet(c: ThemeColors, primary_font: str, theme_name: str = "") -> str:
    # Whether this is a Windows-variant theme (slightly larger radius on some elements)
    is_win = theme_name in ("windows_light", "windows_dark")
    card_radius = "8px" if not is_win else "8px"
    menu_radius = "8px"
    btn_radius = "4px" if not is_win else "6px"
    input_radius = "4px" if not is_win else "6px"

    icon_candidates = [
        (Path(sys._MEIPASS) / "mediaforge" / "resources" / "icons")
        if hasattr(sys, "_MEIPASS")
        else None,
        Path(sys.executable).resolve().parent / "_internal" / "mediaforge" / "resources" / "icons",
        Path(__file__).resolve().parent.parent / "resources" / "icons",
    ]
    icon_dir = next((p for p in icon_candidates if p is not None and p.is_dir()), Path(__file__).resolve().parent.parent / "resources" / "icons")
    checkmark_file = "checkmark_dark.svg" if c.accent_text == "#000000" else "checkmark.svg"
    checkmark_url = str(icon_dir / checkmark_file).replace("\\", "/")

    return f"""
    * {{
        font-family: "{primary_font}", "Segoe UI Variable Text", "Segoe UI Variable", "Noto Sans Khmer", "Kantumruy Pro", "Khmer OS Battambang", "Segoe UI", "Inter", "Leelawadee UI", sans-serif;
        outline: none;
    }}
    QWidget {{
        color: {c.text};
        font-size: 13px;
    }}
    QMainWindow, QWidget#AppRoot {{
        background: {c.window};
    }}

    /* ── Sidebar ──────────────────────────────────────────────────────── */
    QFrame#Sidebar {{
        background: {c.sidebar};
        border: none;
        border-right: 1px solid {c.border};
    }}
    QLabel#SidebarSectionHeader {{
        font-family: "Segoe UI Variable Small", "{primary_font}", sans-serif;
        color: {c.muted};
        font-size: 11px;
        font-weight: 600;
        letter-spacing: 0.5px;
        padding-left: 12px;
        padding-top: 14px;
        padding-bottom: 4px;
    }}
    QPushButton[nav="true"] {{
        min-height: 36px;
        max-height: 36px;
        text-align: left;
        border: 1px solid transparent;
        border-radius: {btn_radius};
        padding: 0 12px;
        color: {c.text};
        background: transparent;
        font-size: 13px;
        font-weight: 500;
    }}
    QPushButton[nav="true"]:hover:!checked {{
        background: {c.raised};
    }}
    QPushButton[nav="true"]:checked {{
        color: {c.accent_text};
        background: {c.accent};
        font-weight: 600;
        border: 1px solid {c.accent};
    }}

    /* ── CommandBar Header ────────────────────────────────────────────── */
    QFrame#CommandBar, QFrame#PlayerHeader {{
        background: {c.surface};
        border: none;
        border-bottom: 1px solid {c.border};
        min-height: 52px;
        max-height: 52px;
    }}
    QFrame#StatusWidget, QFrame#LcdDisplay {{
        background: {c.raised};
        border: 1px solid {c.border};
        border-radius: 20px;
    }}
    QFrame#StatusWidget:hover, QFrame#LcdDisplay:hover {{
        background: {c.surface_elevated};
        border-color: {c.border_strong};
    }}
    QLabel#LcdArtwork {{
        background: transparent;
        border: none;
        min-width: 24px;
        max-width: 24px;
        min-height: 24px;
        max-height: 24px;
        padding: 0px;
        margin: 0px;
        font-size: 15px;
    }}
    QLabel#LcdTitle {{
        font-size: 12px;
        font-weight: 600;
        color: {c.text};
    }}
    QLabel#LcdSubtext {{
        font-size: 11px;
        color: {c.muted};
    }}
    QProgressBar#LcdProgress {{
        min-height: 3px;
        max-height: 3px;
        border: none;
        border-radius: 1px;
        background: {c.border};
        color: transparent;
    }}
    QProgressBar#LcdProgress::chunk {{
        background: {c.accent};
        border-radius: 1px;
    }}

    /* ── Typography ───────────────────────────────────────────────────── */
    QLabel#PageTitle {{
        font-family: "Segoe UI Variable Display", "{primary_font}", sans-serif;
        font-size: 22px;
        font-weight: 600;
        color: {c.text};
        letter-spacing: -0.3px;
    }}
    QLabel#SectionTitle {{
        font-family: "Segoe UI Variable Text", "{primary_font}", sans-serif;
        font-size: 15px;
        font-weight: 600;
        color: {c.text};
    }}
    QLabel#HeroTitle {{
        font-family: "Segoe UI Variable Display", "{primary_font}", sans-serif;
        font-size: 18px;
        font-weight: 600;
        color: {c.text};
    }}
    QLabel#Muted, QLabel[muted="true"] {{
        font-family: "Segoe UI Variable Small", "{primary_font}", sans-serif;
        color: {c.muted};
        font-size: 12px;
    }}
    QLabel#BrandName {{
        font-size: 14px;
        font-weight: 600;
        color: {c.text};
    }}

    /* ── Cards ────────────────────────────────────────────────────────── */
    QFrame#Card, QFrame[card="true"] {{
        background: {c.surface};
        border: 1px solid {c.border};
        border-radius: {card_radius};
    }}
    QFrame#Card:hover, QFrame[card="true"]:hover {{
        background: {c.raised};
    }}

    /* ── Status Pills / Badges ────────────────────────────────────────── */
    QLabel[role="status-success"] {{
        color: {c.success};
        font-size: 11px;
        font-weight: 600;
        background: {c.success_bg};
        border: 1px solid {c.success_border};
        border-radius: 9px;
        padding: 2px 8px;
    }}
    QLabel[role="status-danger"] {{
        color: {c.danger};
        font-size: 11px;
        font-weight: 600;
        background: {c.danger_bg};
        border: 1px solid {c.danger_border};
        border-radius: 9px;
        padding: 2px 8px;
    }}
    QLabel[role="status-warning"] {{
        color: {c.warning};
        font-size: 11px;
        font-weight: 600;
        background: {c.warning_bg};
        border: 1px solid {c.warning_border};
        border-radius: 9px;
        padding: 2px 8px;
    }}
    QLabel[role="status-info"] {{
        color: {c.info};
        font-size: 11px;
        font-weight: 600;
        background: {c.info_bg};
        border: 1px solid {c.info_border};
        border-radius: 9px;
        padding: 2px 8px;
    }}

    /* ── Buttons ──────────────────────────────────────────────────────── */
    QPushButton {{
        min-height: 32px;
        padding: 0 14px;
        background: {c.surface};
        border: 1px solid {c.border};
        border-radius: {btn_radius};
        font-size: 13px;
        font-weight: 500;
        color: {c.text};
    }}
    QPushButton:hover {{
        background: {c.raised};
        border-color: {c.border_strong};
    }}
    QPushButton:pressed {{
        background: {c.surface};
        color: {c.muted};
    }}
    QPushButton:focus {{
        border: 1px solid {c.accent};
    }}
    QPushButton:disabled {{
        color: {c.text_disabled};
        background: {c.surface};
        border-color: {c.border};
    }}
    QPushButton:checked {{
        color: {c.accent_text};
        background: {c.accent};
        border: 1px solid {c.accent};
        font-weight: 500;
    }}
    QPushButton:checked:hover {{
        background: {c.accent_hover};
        border-color: {c.accent_hover};
    }}
    QPushButton[role="primary"] {{
        color: {c.accent_text};
        background: {c.accent};
        border: 1px solid {c.accent};
        font-weight: 600;
    }}
    QPushButton[role="primary"]:hover {{
        background: {c.accent_hover};
        border-color: {c.accent_hover};
    }}
    QPushButton[role="primary"]:disabled {{
        color: {c.text_disabled};
        background: {c.border};
        border-color: {c.border};
    }}
    QPushButton[role="danger"] {{
        color: {c.danger};
        border-color: {c.border};
    }}
    QPushButton[role="danger"]:hover {{
        background: {c.danger_hover_bg};
        border-color: {c.danger};
    }}
    QPushButton[role="success"] {{
        color: {c.success};
        border-color: {c.border};
    }}

    /* ── Form Inputs ──────────────────────────────────────────────────── */
    QPlainTextEdit#UrlInput, QLineEdit#CapsuleInput {{
        background: {c.surface};
        border: 1px solid {c.border};
        border-bottom: 2px solid {c.muted};
        border-radius: {input_radius};
        padding: 8px 12px;
        font-size: 13px;
        selection-background-color: {c.accent};
        selection-color: {c.accent_text};
    }}
    QLineEdit, QTextEdit, QSpinBox, QDoubleSpinBox, QDateEdit {{
        min-height: 32px;
        padding: 2px 10px;
        background: {c.surface};
        border: 1px solid {c.border};
        border-bottom: 2px solid {c.muted};
        border-radius: {input_radius};
        color: {c.text};
        selection-background-color: {c.accent};
        selection-color: {c.accent_text};
    }}
    QLineEdit:focus, QPlainTextEdit:focus, QSpinBox:focus, QTextEdit:focus {{
        border: 1px solid {c.border};
        border-bottom: 2px solid {c.accent};
    }}
    QLineEdit:disabled, QTextEdit:disabled, QSpinBox:disabled {{
        color: {c.text_disabled};
        background: {c.raised};
        border-color: {c.border};
    }}
    QLineEdit[error="true"] {{
        border-bottom: 2px solid {c.danger};
    }}

    /* ── ComboBox ─────────────────────────────────────────────────────── */
    QComboBox {{
        min-height: 32px;
        padding: 4px 10px 4px 12px;
        background: {c.surface};
        border: 1px solid {c.border};
        border-radius: {input_radius};
        color: {c.text};
        font-size: 13px;
        selection-background-color: {c.accent};
        selection-color: {c.accent_text};
    }}
    QComboBox:hover {{
        background: {c.raised};
        border: 1px solid {c.border_strong};
    }}
    QComboBox:on, QComboBox:pressed {{
        background: {c.surface};
        border: 1px solid {c.accent};
    }}
    QComboBox:focus {{
        border: 1px solid {c.accent};
    }}
    QComboBox:disabled {{
        color: {c.text_disabled};
        background: {c.raised};
        border: 1px solid {c.border};
    }}
    QComboBox::drop-down {{
        subcontrol-origin: padding;
        subcontrol-position: top right;
        width: 26px;
        border: none;
        background: transparent;
    }}
    QComboBox::down-arrow {{
        width: 12px;
        height: 12px;
    }}
    QComboBoxPrivateContainer, QComboBox QFrame {{
        background-color: {c.surface_elevated};
        border: 1px solid {c.border};
        border-radius: {menu_radius};
    }}
    QComboBox QAbstractItemView, QComboBox QListView {{
        background-color: {c.surface_elevated};
        color: {c.text};
        border: 1px solid {c.border};
        border-radius: {menu_radius};
        padding: 4px;
        outline: none;
        selection-background-color: {c.accent};
        selection-color: {c.accent_text};
    }}
    QComboBox QAbstractItemView QWidget {{
        background-color: {c.surface_elevated};
        color: {c.text};
    }}
    QComboBox QAbstractItemView::item, QComboBox QListView::item {{
        min-height: 32px;
        padding: 4px 12px;
        border-radius: 4px;
        color: {c.text};
        background-color: transparent;
    }}
    QComboBox QAbstractItemView::item:hover:!selected, QComboBox QListView::item:hover:!selected {{
        background-color: {c.raised};
        color: {c.text};
    }}
    QComboBox QAbstractItemView::item:selected, QComboBox QListView::item:selected {{
        background-color: {c.accent};
        color: {c.accent_text};
        font-weight: 500;
    }}

    /* ── Checkboxes ───────────────────────────────────────────────────── */
    QCheckBox {{
        spacing: 8px;
        font-size: 13px;
        color: {c.text};
    }}
    QCheckBox::indicator {{
        width: 18px;
        height: 18px;
        border-radius: 4px;
        border: 1px solid {c.border};
        background: {c.surface};
    }}
    QCheckBox::indicator:hover {{
        border-color: {c.border_strong};
    }}
    QCheckBox::indicator:checked {{
        background: {c.accent};
        border-color: {c.accent};
        image: url("{checkmark_url}");
    }}
    QCheckBox:disabled {{
        color: {c.text_disabled};
    }}
    QCheckBox::indicator:disabled {{
        border-color: {c.border};
        background: {c.raised};
    }}

    /* ── Radio Buttons ────────────────────────────────────────────────── */
    QRadioButton {{
        spacing: 8px;
        font-size: 13px;
        color: {c.text};
    }}
    QRadioButton::indicator {{
        width: 18px;
        height: 18px;
        border-radius: 9px;
        border: 1px solid {c.border};
        background: {c.surface};
    }}
    QRadioButton::indicator:hover {{
        border-color: {c.border_strong};
    }}
    QRadioButton::indicator:checked {{
        background: {c.accent};
        border: 4px solid {c.accent_text};
    }}

    /* ── Tables / Lists / Trees ───────────────────────────────────────── */
    QTableView, QListView, QTreeView {{
        background: {c.surface};
        alternate-background-color: {c.raised};
        border: 1px solid {c.border};
        border-radius: {card_radius};
        gridline-color: transparent;
        selection-background-color: {c.accent};
        selection-color: {c.accent_text};
        font-size: 13px;
    }}
    QTableView::item {{
        padding: 4px 10px;
        border: none;
    }}
    QTableView::item:hover:!selected, QTreeView::item:hover:!selected, QListView::item:hover:!selected {{
        background: {c.table_row_hover};
    }}
    QTableView::item:selected {{
        background: {c.accent};
        color: {c.accent_text};
        font-weight: 500;
    }}
    QTableView::item:selected:hover {{
        background: {c.accent_hover};
        color: {c.accent_text};
    }}
    QTreeView::item:selected, QListView::item:selected {{
        background: {c.accent};
        color: {c.accent_text};
        font-weight: 500;
    }}
    QTreeView::item:selected:hover, QListView::item:selected:hover {{
        background: {c.accent_hover};
        color: {c.accent_text};
    }}
    QHeaderView::section {{
        min-height: 34px;
        background: {c.surface};
        color: {c.muted};
        border: none;
        border-bottom: 1px solid {c.border};
        padding: 0 12px;
        font-size: 12px;
        font-weight: 600;
        letter-spacing: 0.2px;
    }}
    QHeaderView::section:hover {{
        background: {c.raised};
        color: {c.text};
    }}

    /* ── Progress Bars ────────────────────────────────────────────────── */
    QProgressBar {{
        min-height: 4px;
        max-height: 4px;
        border: none;
        border-radius: 2px;
        background: {c.border};
        color: transparent;
    }}
    QProgressBar::chunk {{
        background: {c.accent};
        border-radius: 2px;
    }}

    /* ── Tabs ─────────────────────────────────────────────────────────── */
    QTabWidget::pane {{
        border: 1px solid {c.border};
        border-radius: {card_radius};
        background: {c.surface};
    }}
    QTabBar::tab {{
        padding: 8px 18px;
        color: {c.muted};
        font-weight: 500;
        border-radius: {btn_radius};
        margin: 3px;
        background: transparent;
    }}
    QTabBar::tab:hover:!selected {{
        color: {c.text};
        background: {c.raised};
    }}
    QTabBar::tab:selected {{
        color: {c.accent_text};
        background: {c.accent};
        border: 1px solid {c.accent};
        font-weight: 600;
    }}

    /* ── Scrollbars ───────────────────────────────────────────────────── */
    QScrollBar:vertical {{
        width: 8px;
        background: transparent;
        margin: 2px;
    }}
    QScrollBar::handle:vertical {{
        background: {c.border};
        border-radius: 4px;
        min-height: 24px;
    }}
    QScrollBar::handle:vertical:hover {{
        background: {c.muted};
    }}
    QScrollBar::add-line:vertical, QScrollBar::sub-line:vertical {{
        height: 0px;
    }}
    QScrollBar:horizontal {{
        height: 8px;
        background: transparent;
        margin: 2px;
    }}
    QScrollBar::handle:horizontal {{
        background: {c.border};
        border-radius: 4px;
        min-width: 24px;
    }}
    QScrollBar::handle:horizontal:hover {{
        background: {c.muted};
    }}
    QScrollBar::add-line:horizontal, QScrollBar::sub-line:horizontal {{
        width: 0px;
    }}

    /* ── Context Menus / Flyouts ──────────────────────────────────────── */
    QMenu {{
        background: {c.surface_elevated};
        border: 1px solid {c.border};
        border-radius: {menu_radius};
        padding: 4px;
    }}
    QMenu::item {{
        padding: 6px 28px 6px 12px;
        border-radius: 4px;
        min-height: 28px;
        font-size: 13px;
        color: {c.text};
    }}
    QMenu::item:selected {{
        background: {c.accent};
        color: {c.accent_text};
    }}
    QMenu::item:disabled {{
        color: {c.text_disabled};
    }}
    QMenu::separator {{
        height: 1px;
        background: {c.border};
        margin: 4px 8px;
    }}
    QMenu::icon {{
        padding-left: 8px;
    }}

    /* ── Dividers / Separators ────────────────────────────────────────── */
    QFrame#CommandBarSep {{
        color: {c.border};
        max-width: 1px;
    }}
    QFrame#SidebarDivider {{
        background: {c.border};
        border: none;
        margin: 4px 4px 6px 4px;
    }}

    /* ── NavButton ────────────────────────────────────────────────────── */
    QPushButton#NavButton {{
        text-align: left;
        padding: 6px 10px 6px 14px;
        border: none;
        border-radius: {btn_radius};
        background: transparent;
        color: {c.text};
        font-size: 13px;
        min-height: 34px;
    }}
    QPushButton#NavButton:hover:!checked {{
        background: {c.raised};
    }}
    QPushButton#NavButton:checked {{
        background: {c.accent};
        border: none;
        font-weight: 600;
        color: {c.accent_text};
    }}
    QPushButton#NavButton:checked:hover {{
        background: {c.accent_hover};
        border: none;
        font-weight: 600;
        color: {c.accent_text};
    }}
    QPushButton#NavButton:pressed {{
        background: {c.surface};
        color: {c.muted};
    }}

    /* ── Dialogs & Popups ─────────────────────────────────────────────── */
    QDialog, QDialog#ContentDialog, QWizard, QWizardPage, QMessageBox {{
        background-color: {c.surface_elevated};
        color: {c.text};
    }}
    QDialog#ContentDialog {{
        border: 1px solid {c.border};
        border-radius: {card_radius};
    }}
    QDialog QLabel, QWizard QLabel, QMessageBox QLabel {{
        color: {c.text};
    }}
    QDialog QLabel#Muted, QDialog QLabel[muted="true"], QWizard QLabel#Muted {{
        color: {c.muted};
        font-size: 12px;
    }}
    QDialog QLineEdit, QWizard QLineEdit {{
        background-color: {c.surface};
        color: {c.text};
        border: 1px solid {c.border};
    }}
    QListWidget {{
        background-color: {c.surface};
        color: {c.text};
        border: 1px solid {c.border};
        border-radius: 6px;
        padding: 3px;
        outline: none;
    }}
    QListWidget::item {{
        padding: 4px 8px;
        border-radius: 4px;
        color: {c.text};
    }}
    QListWidget::item:hover {{
        background: {c.table_row_hover};
    }}
    QListWidget::item:selected {{
        background: {c.accent};
        color: {c.accent_text};
    }}
    QMenu QListWidget, QListWidget#FilterPopupList {{
        background: transparent;
        border: none;
        padding: 2px;
    }}
    QDialogButtonBox QPushButton {{
        min-width: 90px;
        min-height: 32px;
        padding: 5px 16px;
        border-radius: {btn_radius};
        font-size: 13px;
        border: 1px solid {c.border};
        background: {c.surface};
        color: {c.text};
    }}
    QDialogButtonBox QPushButton:hover {{
        background: {c.raised};
        border-color: {c.border_strong};
    }}
    QDialogButtonBox QPushButton:default, QDialogButtonBox QPushButton[role="primary"] {{
        background: {c.accent};
        color: {c.accent_text};
        border: 1px solid {c.accent};
        font-weight: 600;
    }}
    QDialogButtonBox QPushButton:default:hover, QDialogButtonBox QPushButton[role="primary"]:hover {{
        background: {c.accent_hover};
    }}

    /* ── ToolTips ─────────────────────────────────────────────────────── */
    QToolTip {{
        color: {c.text};
        background: {c.surface_elevated};
        border: 1px solid {c.border};
        border-radius: 4px;
        padding: 5px 9px;
        font-size: 12px;
    }}

    /* ── Status Labels ────────────────────────────────────────────────── */
    QLabel[state="success"] {{ color: {c.success}; font-weight: 600; }}
    QLabel[state="warning"] {{ color: {c.warning}; font-weight: 600; }}
    QLabel[state="danger"]  {{ color: {c.danger};  font-weight: 600; }}
    QLabel[state="info"]    {{ color: {c.info};    font-weight: 600; }}
"""
