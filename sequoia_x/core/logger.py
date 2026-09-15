"""日志模块：终端经 rich 带颜色输出，同时全量落盘到仓库 log/ 目录。"""

import logging
from pathlib import Path

from rich.logging import RichHandler

_FORMAT = "%(name)s - %(message)s"
_LOG_DIR = Path(__file__).resolve().parents[2] / "log"

# 全进程共享一个文件 handler，避免多个 logger 重复打开同一日志文件
_file_handler: logging.FileHandler | None = None


def _get_file_handler() -> logging.FileHandler:
    global _file_handler
    if _file_handler is None:
        _LOG_DIR.mkdir(exist_ok=True)
        _file_handler = logging.FileHandler(
            _LOG_DIR / "sequoia.log", encoding="utf-8"
        )
        _file_handler.setFormatter(logging.Formatter(
            "%(asctime)s %(name)s %(levelname)s %(message)s"))
    return _file_handler


def get_logger(name: str) -> logging.Logger:
    """
    工厂函数，返回配置了 RichHandler + 文件落盘的 Logger 实例。

    支持 DEBUG/INFO/WARNING/ERROR 四级日志，由 rich 自动以不同颜色渲染。
    每条日志包含时间戳、模块名和日志级别，并追加写入 log/sequoia.log。
    同名 logger 不重复添加 handler（幂等性）。

    Args:
        name: logger 名称，通常传入 __name__。

    Returns:
        logging.Logger: 配置好的 Logger 实例。
    """
    logger = logging.getLogger(name)

    if logger.handlers:
        return logger

    handler = RichHandler(
        rich_tracebacks=True,
        show_path=False,
        log_time_format="[%Y-%m-%d %H:%M:%S]",
    )
    handler.setFormatter(logging.Formatter(_FORMAT))

    logger.addHandler(handler)
    logger.addHandler(_get_file_handler())
    logger.setLevel(logging.DEBUG)
    logger.propagate = False

    return logger
