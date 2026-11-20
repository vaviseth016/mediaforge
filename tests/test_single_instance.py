"""Unit tests for SingleInstanceManager."""

from __future__ import annotations

import time
import uuid
from PySide6.QtWidgets import QApplication
from mediaforge.services.single_instance import SingleInstanceManager


def test_single_instance_guard(qt_app: QApplication) -> None:
    test_server_name = f"mediaforge_test_ipc_{uuid.uuid4().hex[:8]}"

    instance1 = SingleInstanceManager(server_name=test_server_name)
    assert instance1.is_another_instance_running() is False

    assert instance1.start_server() is True

    instance2 = SingleInstanceManager(server_name=test_server_name)
    assert instance2.is_another_instance_running("SHOW_WINDOW") is True

    instance1.close()
    instance2.close()
