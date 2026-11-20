from __future__ import annotations

import os
from collections.abc import Iterator

import pytest
from PySide6.QtWidgets import QApplication

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")


@pytest.fixture(scope="session")
def qt_app() -> Iterator[QApplication]:
    app = QApplication.instance()
    owned = app is None
    if app is None:
        app = QApplication(["mediaforge-tests"])
    assert isinstance(app, QApplication)
    yield app
    if owned:
        app.quit()


@pytest.fixture(autouse=True)
def _cleanup_qt_widgets() -> Iterator[None]:
    """Destroy leftover top-level Qt widgets after each test so QSS re-polishing never degrades O(N^2)."""
    yield
    app = QApplication.instance()
    if isinstance(app, QApplication):
        for widget in list(app.topLevelWidgets()):
            try:
                widget.close()
                widget.deleteLater()
            except RuntimeError:
                pass
        app.processEvents()
