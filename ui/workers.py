# -*- coding: utf-8 -*-
"""Small QThread helpers for background work without freezing the UI."""
from __future__ import annotations

import threading
from typing import Any, Callable

from PySide6.QtCore import QThread, Signal


class TaskThread(QThread):
    succeeded = Signal(object)
    failed = Signal(str)

    def __init__(self, fn: Callable[[], Any], parent: Any = None) -> None:
        super().__init__(parent)
        self._fn = fn

    def run(self) -> None:  # noqa: D401
        try:
            result = self._fn()
        except Exception as exc:
            self.failed.emit(str(exc))
            return
        self.succeeded.emit(result)


def run_task(
    owner: Any,
    fn: Callable[[], Any],
    on_success: Callable[[Any], None],
    on_error: Callable[[str], None] | None = None,
) -> TaskThread:
    """Run ``fn`` in a worker thread; callbacks run on the UI thread."""
    thread = TaskThread(fn, owner)
    thread.succeeded.connect(on_success)
    if on_error is not None:
        thread.failed.connect(on_error)
    thread.finished.connect(thread.deleteLater)
    thread.start()
    return thread


class StreamThread(QThread):
    delta = Signal(str)
    completed = Signal(str)
    failed = Signal(str)

    def __init__(
        self,
        fn: Callable[[threading.Event, Callable[[str], None]], str],
        parent: Any = None,
    ) -> None:
        super().__init__(parent)
        self._fn = fn
        self.cancel_event = threading.Event()

    def cancel(self) -> None:
        self.cancel_event.set()

    def run(self) -> None:  # noqa: D401
        try:
            result = self._fn(self.cancel_event, self.delta.emit)
        except Exception as exc:
            self.failed.emit(str(exc))
            return
        self.completed.emit(result or "")
