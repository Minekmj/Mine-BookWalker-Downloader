import threading
import time
from PySide6.QtCore import QCoreApplication, QThread, Qt
from shiboken6 import isValid

_REGISTRY_LOCK = threading.Lock()
_ACTIVE_THREADS = set()


class SafeQThread(QThread):
    def __init__(self, parent=None):
        super().__init__(None)
        self._safe_cancelled = False
        self._safe_owner = parent
        self._safe_registered = False
        self.finished.connect(self._on_safe_finished, Qt.ConnectionType.QueuedConnection)

    def start(self, priority=QThread.Priority.InheritPriority):
        with _REGISTRY_LOCK:
            _ACTIVE_THREADS.add(self)
            self._safe_registered = True
        self._safe_cancelled = False
        super().start(priority)

    def cancel(self):
        self._safe_cancelled = True

    def is_cancelled(self) -> bool:
        return bool(self._safe_cancelled or self.isInterruptionRequested())

    def safe_stop(self, wait_ms: int = 3000) -> bool:
        try:
            if not isValid(self):
                return True
        except RuntimeError:
            return True
        try:
            self.cancel()
        except Exception:
            pass
        try:
            self.requestInterruption()
        except Exception:
            pass
        try:
            self.quit()
        except Exception:
            pass
        try:
            if self.isRunning():
                if wait_ms > 0:
                    return bool(self.wait(int(wait_ms)))
                return False
            return True
        except RuntimeError:
            return True

    def _on_safe_finished(self):
        with _REGISTRY_LOCK:
            _ACTIVE_THREADS.discard(self)
            self._safe_registered = False
        try:
            if isValid(self):
                self.deleteLater()
        except RuntimeError:
            pass


def get_active_safe_threads():
    with _REGISTRY_LOCK:
        return list(_ACTIVE_THREADS)


def shutdown_all_safe_threads(timeout_ms: int = 5000):
    deadline = time.monotonic() + max(0.2, float(timeout_ms) / 1000.0)
    threads = get_active_safe_threads()
    for t in threads:
        try:
            if not isValid(t):
                with _REGISTRY_LOCK:
                    _ACTIVE_THREADS.discard(t)
                continue
            t.cancel()
            t.requestInterruption()
            t.quit()
        except Exception:
            pass
    for t in threads:
        try:
            if not isValid(t):
                with _REGISTRY_LOCK:
                    _ACTIVE_THREADS.discard(t)
                continue
            app = QCoreApplication.instance()
            if app is not None:
                app.processEvents()
            rem_ms = max(0, int((deadline - time.monotonic()) * 1000))
            if t.isRunning() and rem_ms > 0:
                t.wait(rem_ms)
            if t.isRunning():
                t.terminate()
                t.wait(500)
            if not t.isRunning():
                with _REGISTRY_LOCK:
                    _ACTIVE_THREADS.discard(t)
        except Exception:
            with _REGISTRY_LOCK:
                _ACTIVE_THREADS.discard(t)