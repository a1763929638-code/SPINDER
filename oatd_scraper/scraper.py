"""
主爬虫 — 使用 Playwright 驱动 Chromium 绕过 Cloudflare Bot 防护。

架构：
  - 生产者：遍历搜索页 offset，抓取 HTML，将详情页 URL 推入队列
  - 消费者池：每个 worker 持有一个独立的 Playwright Page，
               负责抓取详情页并写入数据库
  - 令牌桶限速：所有 worker 共享，平滑请求频率
  - 断点续爬：已完成的搜索页 offset 持久化到 SQLite → 安全重启
"""

import asyncio
import logging
import signal
from typing import Any, Dict, List, Optional, Set

from playwright.async_api import Browser, Page, async_playwright

from .parser import OATDRecordParser, OATDSearchParser
from .storage import Database
from .utils import ProgressStats, RateLimiter, retry_async

logger = logging.getLogger("oatd.scraper")

# Cloudflare 挑战页关键词，检测到则等待页面跳转完成
_CF_MARKERS = ("Just a moment", "Enable JavaScript and cookies", "cf-browser-verification")


class OATDScraper:
    def __init__(self, cfg: Dict[str, Any]) -> None:
        self.cfg = cfg
        self.base_url: str = cfg["base_url"]
        self.search_url: str = cfg["search_url"]
        self.max_records: int = cfg["max_records"]
        self.per_page: int = cfg.get("records_per_page", 10)
        self.concurrency: int = cfg.get("concurrency", 5)          # 浏览器 Page 数量
        self.search_concurrency: int = cfg.get("search_concurrency", 2)
        self.delay: float = cfg.get("request_delay", 1.0)          # Playwright 模式建议 ≥1s
        self.timeout: int = cfg.get("timeout", 30) * 1000          # Playwright 用毫秒
        self.retry_times: int = cfg.get("retry_times", 3)
        self.retry_delay: float = cfg.get("retry_delay", 5.0)
        self.retry_backoff: float = cfg.get("retry_backoff", 2.0)
        self.output_dir: str = cfg["output_dir"]
        self.db_path: str = cfg["db_path"]
        self.export_formats: List[str] = cfg.get("export_formats", ["json", "csv"])
        self.proxy: Optional[str] = cfg.get("proxy")
        self.status_interval: int = cfg.get("status_interval", 50)

        self.db = Database(self.db_path)
        self.search_parser = OATDSearchParser()
        self.record_parser = OATDRecordParser()

        # asyncio 对象必须在运行循环内创建（Python 3.9 兼容性）
        self.rate_limiter: RateLimiter
        self.stats: ProgressStats
        self._record_queue: asyncio.Queue
        self._shutdown: asyncio.Event
        self._seen_urls: Set[str] = set()

    # ------------------------------------------------------------------
    # 浏览器工厂
    # ------------------------------------------------------------------
    async def _make_browser(self, pw) -> Browser:
        launch_args: Dict[str, Any] = {
            "headless": True,
            "args": [
                "--no-sandbox",
                "--disable-setuid-sandbox",
                "--disable-blink-features=AutomationControlled",
            ],
        }
        if self.proxy:
            launch_args["proxy"] = {"server": self.proxy}
        return await pw.chromium.launch(**launch_args)

    async def _new_page(self, browser: Browser) -> Page:
        ctx = await browser.new_context(
            user_agent=(
                "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
                "AppleWebKit/537.36 (KHTML, like Gecko) "
                "Chrome/121.0.0.0 Safari/537.36"
            ),
            locale="en-US",
            viewport={"width": 1280, "height": 800},
        )
        page = await ctx.new_page()
        # 隐藏 webdriver 特征
        await page.add_init_script(
            "Object.defineProperty(navigator,'webdriver',{get:()=>undefined})"
        )
        return page

    # ------------------------------------------------------------------
    # 核心抓取（带 Cloudflare 等待 + 重试）
    # ------------------------------------------------------------------
    async def _fetch(self, page: Page, url: str) -> Optional[str]:
        await self.rate_limiter.acquire()

        for attempt in range(self.retry_times):
            try:
                await page.goto(url, wait_until="domcontentloaded", timeout=self.timeout)

                # 等待 Cloudflare 挑战通过（最多 15 秒）
                for _ in range(15):
                    content = await page.content()
                    if not any(marker in content for marker in _CF_MARKERS):
                        return content
                    logger.debug("等待 Cloudflare 验证通过…")
                    await asyncio.sleep(1)

                # 超时仍是挑战页
                logger.warning("Cloudflare 挑战未通过: %s", url)
                return None

            except Exception as exc:
                if attempt < self.retry_times - 1:
                    wait = self.retry_delay * (self.retry_backoff ** attempt)
                    logger.warning("抓取失败 (尝试 %d/%d) %s: %s，%.1fs 后重试",
                                   attempt + 1, self.retry_times, url, exc, wait)
                    await asyncio.sleep(wait)
                else:
                    logger.error("抓取放弃 %s: %s", url, exc)
                    return None
        return None

    # ------------------------------------------------------------------
    # 生产者：搜索页 → URL 队列
    # ------------------------------------------------------------------
    async def _produce_search_pages(self, browser: Browser) -> None:
        completed = self.db.completed_offsets()
        sem = asyncio.Semaphore(self.search_concurrency)
        pages = [await self._new_page(browser) for _ in range(self.search_concurrency)]

        # 先抓第一页获取总数
        first_html = await self._fetch(pages[0], f"{self.search_url}?q=*&start=0")
        if first_html:
            total = self.search_parser.get_total_results(first_html)
            if total:
                logger.info("OATD 共收录约 %d 篇论文", total)
            results = self.search_parser.parse_search_page(first_html, self.base_url)
            await self._enqueue_results(results)
            self.db.mark_search_offset_done(0)
            completed.add(0)

        needed_pages = (self.max_records // self.per_page) + 50
        offsets = [o for o in range(self.per_page, needed_pages * self.per_page, self.per_page)
                   if o not in completed]

        logger.info("需要抓取 %d 个搜索页，目标 %d 条记录", len(offsets), self.max_records)

        page_idx = 0

        async def fetch_one(offset: int) -> None:
            nonlocal page_idx
            if self.db.count_records() >= self.max_records or self._shutdown.is_set():
                return
            url = f"{self.search_url}?q=*&start={offset}"
            async with sem:
                idx = page_idx % len(pages)
                page_idx += 1
                html = await self._fetch(pages[idx], url)

            if html is None:
                await self.stats.inc("search_pages_failed")
                self.db.log_failure(url, "fetch_failed")
                return

            results = self.search_parser.parse_search_page(html, self.base_url)
            await self.stats.inc("search_pages_done")
            await self._enqueue_results(results)
            self.db.mark_search_offset_done(offset)

        for offset in offsets:
            if self.db.count_records() >= self.max_records or self._shutdown.is_set():
                break
            await fetch_one(offset)

        for p in pages:
            await p.close()

        # 发送结束信号给消费者
        for _ in range(self.concurrency):
            await self._record_queue.put(None)

        logger.info("生产者完成，共发现 %d 条 URL", self.stats.records_found)

    async def _enqueue_results(self, results: list) -> None:
        for r in results:
            detail_url = r.get("detail_url")
            if detail_url and detail_url not in self._seen_urls:
                if not self.db.url_exists(detail_url):
                    self._seen_urls.add(detail_url)
                    await self._record_queue.put(detail_url)
                    await self.stats.inc("records_found")

    # ------------------------------------------------------------------
    # 消费者：详情页 → 解析 → 入库
    # ------------------------------------------------------------------
    async def _consume_records(self, browser: Browser, worker_id: int) -> None:
        page = await self._new_page(browser)
        logger.debug("消费者 %d 已启动", worker_id)

        while not self._shutdown.is_set():
            try:
                detail_url = await asyncio.wait_for(self._record_queue.get(), timeout=5.0)
            except asyncio.TimeoutError:
                continue

            if detail_url is None:
                self._record_queue.task_done()
                break

            try:
                html = await self._fetch(page, detail_url)
                if html:
                    record = self.record_parser.parse_record_page(html, detail_url)
                    inserted = self.db.insert_paper(record)
                    if inserted:
                        await self.stats.inc("records_saved")
                        saved = self.stats.records_saved
                        if saved % self.status_interval == 0:
                            logger.info("进度: %s", self.stats.summary())
                        if saved >= self.max_records:
                            self._shutdown.set()
                    else:
                        await self.stats.inc("records_failed")
                else:
                    self.db.log_failure(detail_url, "empty_response")
                    await self.stats.inc("records_failed")
            except Exception as exc:
                logger.error("处理记录出错 %s: %s", detail_url, exc)
                self.db.log_failure(detail_url, str(exc))
                await self.stats.inc("records_failed")
            finally:
                self._record_queue.task_done()

        await page.close()
        logger.debug("消费者 %d 退出", worker_id)

    # ------------------------------------------------------------------
    # 监控协程
    # ------------------------------------------------------------------
    async def _monitor(self) -> None:
        while not self._shutdown.is_set():
            await asyncio.sleep(60)
            total_db = self.db.count_records()
            with_pdf = self.db.count_with_pdf()
            logger.info(
                "监控 | DB记录=%d (%.1f%%有PDF) | %s",
                total_db,
                100 * with_pdf / total_db if total_db else 0,
                self.stats.summary(),
            )

    # ------------------------------------------------------------------
    # 主入口
    # ------------------------------------------------------------------
    async def run(self) -> None:
        # 在运行循环内初始化 asyncio 对象（Python 3.9 兼容）
        self.rate_limiter = RateLimiter(rate=1.0 / self.delay)
        self.stats = ProgressStats()
        self._record_queue = asyncio.Queue(maxsize=200)
        self._shutdown = asyncio.Event()

        self.db.connect()

        # 从数据库加载已爬取的 URL（断点续爬）
        assert self.db._conn is not None
        cur = self.db._conn.execute("SELECT detail_url FROM papers")
        for row in cur.fetchall():
            self._seen_urls.add(row[0])
        logger.info("断点续爬：数据库已有 %d 条记录", len(self._seen_urls))

        # 优雅退出信号
        loop = asyncio.get_running_loop()
        for sig in (signal.SIGINT, signal.SIGTERM):
            try:
                loop.add_signal_handler(sig, self._shutdown.set)
            except (NotImplementedError, AttributeError):
                pass

        async with async_playwright() as pw:
            browser = await self._make_browser(pw)
            logger.info("Chromium 浏览器已启动（无头模式）")

            monitor_task = asyncio.create_task(self._monitor())
            consumers = [
                asyncio.create_task(self._consume_records(browser, i))
                for i in range(self.concurrency)
            ]
            producer_task = asyncio.create_task(self._produce_search_pages(browser))

            try:
                await asyncio.gather(producer_task, *consumers)
            except asyncio.CancelledError:
                logger.info("已取消，保存进度中…")
            finally:
                self._shutdown.set()
                monitor_task.cancel()
                for c in consumers:
                    c.cancel()
                await asyncio.gather(monitor_task, *consumers, return_exceptions=True)

            await browser.close()

        logger.info("爬取完成。最终统计: %s", self.stats.summary())
        logger.info("数据库: %d 条 | 含 PDF URL: %d 条",
                    self.db.count_records(), self.db.count_with_pdf())

        logger.info("正在导出数据…")
        exported = self.db.export_all(self.output_dir, self.export_formats)
        for fmt, path in exported.items():
            logger.info("已导出 %s → %s", fmt.upper(), path)

        self.db.close()
