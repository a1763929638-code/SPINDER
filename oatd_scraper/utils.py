"""
工具函数：日志初始化、异步重试装饰器、令牌桶限速器、进度统计。
"""

import asyncio
import logging
import sys
import time
from datetime import datetime
from functools import wraps
from pathlib import Path
from typing import Any, Callable, Tuple, Type


def setup_logging(log_dir: str, log_level: str = "INFO", name: str = "oatd") -> logging.Logger:
    """配置日志，同时输出到控制台和带时间戳的日志文件。"""
    Path(log_dir).mkdir(parents=True, exist_ok=True)

    logger = logging.getLogger(name)
    logger.setLevel(getattr(logging, log_level.upper(), logging.INFO))
    logger.handlers.clear()

    fmt = logging.Formatter(
        "%(asctime)s [%(levelname)-8s] %(name)s: %(message)s",
        datefmt="%Y-%m-%d %H:%M:%S",
    )

    # Console handler
    ch = logging.StreamHandler(sys.stdout)
    ch.setFormatter(fmt)
    logger.addHandler(ch)

    # File handler
    log_file = Path(log_dir) / f"scraper_{datetime.now().strftime('%Y%m%d_%H%M%S')}.log"
    fh = logging.FileHandler(log_file, encoding="utf-8")
    fh.setFormatter(fmt)
    logger.addHandler(fh)

    return logger


def retry_async(
    max_retries: int = 3,
    delay: float = 5.0,
    backoff: float = 2.0,
    exceptions: Tuple[Type[Exception], ...] = (Exception,),
):
    """异步重试装饰器，使用指数退避策略。"""

    def decorator(func: Callable) -> Callable:
        @wraps(func)
        async def wrapper(*args, **kwargs) -> Any:
            last_exc: Exception | None = None
            for attempt in range(max_retries):
                try:
                    return await func(*args, **kwargs)
                except exceptions as exc:
                    last_exc = exc
                    if attempt < max_retries - 1:
                        wait = delay * (backoff ** attempt)
                        logger = logging.getLogger("oatd.retry")
                        logger.warning(
                            "Attempt %d/%d failed for %s: %s. Retrying in %.1fs…",
                            attempt + 1,
                            max_retries,
                            func.__name__,
                            exc,
                            wait,
                        )
                        await asyncio.sleep(wait)
            raise last_exc  # type: ignore[misc]

        return wrapper

    return decorator


class RateLimiter:
    """令牌桶限速器，用于异步协程的请求速率控制。"""

    def __init__(self, rate: float, per: float = 1.0):
        self._rate = rate
        self._per = per
        self._allowance = rate
        self._last_check = time.monotonic()
        self._lock: asyncio.Lock | None = None

    def _get_lock(self) -> asyncio.Lock:
        # 懒加载 Lock，确保在运行中的事件循环内创建（Python 3.9 兼容）
        if self._lock is None:
            self._lock = asyncio.Lock()
        return self._lock

    async def acquire(self) -> None:
        async with self._get_lock():
            now = time.monotonic()
            elapsed = now - self._last_check
            self._last_check = now
            self._allowance += elapsed * (self._rate / self._per)
            if self._allowance > self._rate:
                self._allowance = self._rate
            if self._allowance < 1.0:
                sleep_for = (1.0 - self._allowance) * (self._per / self._rate)
                await asyncio.sleep(sleep_for)
                self._allowance = 0.0
            else:
                self._allowance -= 1.0


class ProgressStats:
    """线程安全的采集进度计数器。"""

    def __init__(self) -> None:
        self._lock: asyncio.Lock | None = None
        self.search_pages_done = 0
        self.search_pages_failed = 0
        self.records_found = 0
        self.records_saved = 0
        self.records_failed = 0
        self.start_time = time.monotonic()

    async def inc(self, field: str, amount: int = 1) -> None:
        if self._lock is None:
            self._lock = asyncio.Lock()
        async with self._lock:
            setattr(self, field, getattr(self, field) + amount)

    def elapsed_str(self) -> str:
        secs = int(time.monotonic() - self.start_time)
        h, rem = divmod(secs, 3600)
        m, s = divmod(rem, 60)
        return f"{h:02d}:{m:02d}:{s:02d}"

    def rate(self) -> float:
        elapsed = time.monotonic() - self.start_time
        return self.records_saved / elapsed if elapsed > 0 else 0.0

    def summary(self) -> str:
        return (
            f"Elapsed={self.elapsed_str()} | "
            f"SearchPages={self.search_pages_done}(fail={self.search_pages_failed}) | "
            f"Records found={self.records_found} saved={self.records_saved} "
            f"failed={self.records_failed} | "
            f"Rate={self.rate():.1f} rec/s"
        )
