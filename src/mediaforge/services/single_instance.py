"""Single instance application guard via QLocalServer / QLocalSocket IPC."""

from __future__ import annotations

import logging

from PySide6.QtCore import QObject, Signal, Slot
from PySide6.QtNetwork import QLocalServer, QLocalSocket

logger = logging.getLogger("mediaforge.single_instance")

DEFAULT_SERVER_NAME = "mediaforge_single_instance_ipc"


class SingleInstanceManager(QObject):
    """Ensures only a single instance of MediaForge runs per user desktop session."""

    message_received = Signal(str)

    def __init__(
        self,
        server_name: str = DEFAULT_SERVER_NAME,
        parent: QObject | None = None,
    ) -> None:
        super().__init__(parent)
        self.server_name = server_name
        self._server: QLocalServer | None = None

    def is_another_instance_running(self, message_to_send: str = "SHOW_WINDOW") -> bool:
        """Check if an instance is already active.

        If active, transmits the message (e.g. SHOW_WINDOW) and returns True.
        If inactive, returns False.
        """
        socket = QLocalSocket()
        socket.connectToServer(self.server_name)
        if socket.waitForConnected(600):
            try:
                payload = message_to_send.encode("utf-8") + b"\n"
                socket.write(payload)
                socket.flush()
                socket.waitForBytesWritten(600)
                socket.disconnectFromServer()
                socket.waitForDisconnected(600)
            except Exception as exc:
                logger.debug("Failed sending message to existing instance: %s", exc)
            return True
        return False

    def start_server(self) -> bool:
        """Start the local IPC server listening for secondary instances."""
        QLocalServer.removeServer(self.server_name)
        self._server = QLocalServer(self)
        self._server.newConnection.connect(self._on_new_connection)
        listening = self._server.listen(self.server_name)
        if listening:
            logger.debug("Single instance IPC server listening on %s", self.server_name)
        else:
            logger.warning("Could not start single instance IPC server on %s", self.server_name)
        return listening

    @Slot()
    def _on_new_connection(self) -> None:
        if not self._server:
            return
        socket = self._server.nextPendingConnection()
        if not socket:
            return

        def _read_and_emit() -> None:
            raw = socket.readAll().data().decode("utf-8", errors="ignore").strip()
            if raw:
                self.message_received.emit(raw)

        socket.readyRead.connect(_read_and_emit)
        socket.disconnected.connect(_read_and_emit)
        socket.disconnected.connect(socket.deleteLater)

        if socket.bytesAvailable() > 0:
            _read_and_emit()

    def close(self) -> None:
        """Clean up local socket server."""
        if self._server:
            self._server.close()
            QLocalServer.removeServer(self.server_name)
            self._server = None


__all__ = ["SingleInstanceManager", "DEFAULT_SERVER_NAME"]
