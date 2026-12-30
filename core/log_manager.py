import logging
import os
from datetime import datetime
from typing import Optional, Callable, List


class ToggleableFileHandler(logging.FileHandler):
    def __init__(self, filename, mode='a', encoding=None, delay=False):
        super().__init__(filename, mode, encoding, delay)
        self.enabled = True

    def emit(self, record):
        if self.enabled:
            super().emit(record)


class LogManager:
    def __init__(self, log_file_path: Optional[str] = None):
        self.log_file_path = log_file_path
        self._logger = logging.getLogger("MayaRenderTool")
        self._logger.setLevel(logging.DEBUG)
        self._logger.handlers.clear()
        self._file_handler = None
        self._file_handler_enabled = False

        formatter = logging.Formatter(
            '%(asctime)s - %(levelname)s - %(message)s',
            datefmt='%Y-%m-%d %H:%M:%S'
        )

        self._formatter = formatter

        self._callbacks: List[Callable[[str, str], None]] = []

    def _create_file_handler(self):
        if self._file_handler is None and self.log_file_path:
            log_dir = os.path.dirname(self.log_file_path)
            if log_dir:
                os.makedirs(log_dir, exist_ok=True)
            self._file_handler = ToggleableFileHandler(self.log_file_path, encoding='utf-8')
            self._file_handler.setLevel(logging.DEBUG)
            self._file_handler.setFormatter(self._formatter)
            self._file_handler.enabled = self._file_handler_enabled
            self._logger.addHandler(self._file_handler)

    def set_file_logging_enabled(self, enabled: bool):
        self._file_handler_enabled = enabled
        if enabled:
            self._create_file_handler()
        if self._file_handler:
            self._file_handler.enabled = enabled

    def add_callback(self, callback):
        self._callbacks.append(callback)

    def remove_callback(self, callback):
        if callback in self._callbacks:
            self._callbacks.remove(callback)

    def _emit(self, level: str, message: str):
        timestamp = datetime.now().strftime('%Y-%m-%d %H:%M:%S')
        formatted_message = f"[{timestamp}] [{level}] {message}"

        log_method = getattr(self._logger, level.lower() if level != 'SUCCESS' else 'info')
        log_method(message)

        for callback in self._callbacks:
            callback(formatted_message, level)

    def info(self, message: str):
        self._emit('INFO', message)

    def success(self, message: str):
        self._emit('SUCCESS', message)

    def warning(self, message: str):
        self._emit('WARNING', message)

    def error(self, message: str):
        self._emit('ERROR', message)

    def debug(self, message: str):
        self._emit('DEBUG', message)

    def clear(self):
        pass