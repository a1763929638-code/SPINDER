"""
OAI-PMH 元数据采集器

OAI-PMH (Open Archives Initiative Protocol for Metadata Harvesting) 是
OATD 所有源仓库遵循的标准协议。直接从这些仓库采集数据：
  - 无 Cloudflare 防护
  - 结构化 XML 数据，比 HTML 解析更可靠
  - 标准协议，通用性强

协议流程：
  GET /oai?verb=ListRecords&metadataPrefix=oai_dc
  → XML 响应，含 <resumptionToken> 用于翻页
  → 重复请求直到无 resumptionToken 或达到目标数量
"""

import asyncio
import logging
import time
import xml.etree.ElementTree as ET
from typing import Any, Dict, Iterator, List, Optional, Tuple
from urllib.parse import urlencode

import aiohttp

from .storage import Database
from .utils import ProgressStats, RateLimiter, retry_async

logger = logging.getLogger("oatd.oai")

# OAI-PMH XML 命名空间
NS = {
    "oai":    "http://www.openarchives.org/OAI/2.0/",
    "dc":     "http://purl.org/dc/elements/1.1/",
    "oai_dc": "http://www.openarchives.org/OAI/2.0/oai_dc/",
}

# 已知可公开访问的 OAI-PMH 学位论文仓库
# 这些仓库均被 OATD 收录
DEFAULT_REPOSITORIES = [
    {
        "name": "MIT DSpace (麻省理工)",
        "base_url": "https://dspace.mit.edu/oai/request",
        "metadata_prefix": "oai_dc",
        "set_spec": "com_1721.1_7582",   # Theses & Dissertations
    },
    {
        "name": "Virginia Tech VTechWorks",
        "base_url": "https://vtechworks.lib.vt.edu/oai/request",
        "metadata_prefix": "oai_dc",
        "set_spec": None,
    },
    {
        "name": "Purdue e-Pubs",
        "base_url": "https://docs.lib.purdue.edu/do/oai/",
        "metadata_prefix": "oai_dc",
        "set_spec": None,
    },
    {
        "name": "Edinburgh Research Archive",
        "base_url": "https://era.ed.ac.uk/oai/request",
        "metadata_prefix": "oai_dc",
        "set_spec": None,
    },
    {
        "name": "University of Southampton ePrints",
        "base_url": "https://eprints.soton.ac.uk/cgi/oai2",
        "metadata_prefix": "oai_dc",
        "set_spec": "type:thesis",
    },
]


class OAIRecord:
    """解析单条 OAI-PMH 记录"""

    def __init__(self, record_el: ET.Element, repo_name: str) -> None:
        self.data: Dict[str, Any] = {"institution": repo_name}
        self._parse(record_el)

    def _text(self, el: ET.Element, tag: str, ns_key: str) -> Optional[str]:
        found = el.find(f"{{{NS[ns_key]}}}{tag}")
        return found.text.strip() if found is not None and found.text else None

    def _all_text(self, el: ET.Element, tag: str, ns_key: str) -> List[str]:
        return [
            e.text.strip()
            for e in el.findall(f"{{{NS[ns_key]}}}{tag}")
            if e.text
        ]

    def _parse(self, record_el: ET.Element) -> None:
        # Header
        header = record_el.find(f"{{{NS['oai']}}}header")
        if header is not None:
            ident = header.find(f"{{{NS['oai']}}}identifier")
            if ident is not None and ident.text:
                self.data["handle_url"] = ident.text.strip()
                self.data["detail_url"] = ident.text.strip()

        # Dublin Core 元数据
        metadata = record_el.find(f"{{{NS['oai']}}}metadata")
        if metadata is None:
            return
        dc = metadata.find(f"{{{NS['oai_dc']}}}dc")
        if dc is None:
            return

        self.data["title"] = self._text(dc, "title", "dc")
        authors = self._all_text(dc, "creator", "dc")
        self.data["author"] = "; ".join(authors) if authors else None

        descriptions = self._all_text(dc, "description", "dc")
        # 最长的 description 通常是摘要
        if descriptions:
            self.data["abstract"] = max(descriptions, key=len)

        subjects = self._all_text(dc, "subject", "dc")
        self.data["keywords"] = "; ".join(subjects) if subjects else None

        # 从日期字段中提取 4 位年份
        dates = self._all_text(dc, "date", "dc")
        import re
        for d in dates:
            m = re.search(r"\b(19|20)\d{2}\b", d)
            if m:
                self.data["year"] = m.group(0)
                break

        # 机构：优先使用 dc:publisher，其次使用仓库名
        publishers = self._all_text(dc, "publisher", "dc")
        if publishers:
            self.data["institution"] = publishers[0]

        # 从标识符字段中查找 PDF URL
        identifiers = self._all_text(dc, "identifier", "dc")
        for ident in identifiers:
            if ident.startswith("http") or ident.startswith("https"):
                if ident.endswith(".pdf") or "pdf" in ident.lower():
                    self.data["pdf_url"] = ident
                elif not self.data.get("detail_url") or "oai:" in self.data.get("detail_url", ""):
                    self.data["detail_url"] = ident

        # 语言
        langs = self._all_text(dc, "language", "dc")
        if langs:
            self.data["language"] = langs[0]

        # 学位类型
        types = self._all_text(dc, "type", "dc")
        if types:
            self.data["degree_type"] = "; ".join(types)

    def to_dict(self) -> Dict[str, Any]:
        return self.data


class OAIHarvester:
    """
    异步 OAI-PMH 采集器，支持多仓库、断点续爬、速率限制。
    """

    def __init__(self, cfg: Dict[str, Any]) -> None:
        self.max_records: int = cfg.get("max_records", 5500)
        self.delay: float = cfg.get("request_delay", 0.5)
        self.timeout: int = cfg.get("timeout", 30)
        self.retry_times: int = cfg.get("retry_times", 3)
        self.retry_delay: float = cfg.get("retry_delay", 5.0)
        self.output_dir: str = cfg["output_dir"]
        self.db_path: str = cfg["db_path"]
        self.export_formats: List[str] = cfg.get("export_formats", ["json", "csv"])
        self.status_interval: int = cfg.get("status_interval", 100)
        self.user_agent: str = cfg.get(
            "user_agent", "OAI-Harvester/1.0 (research; contact@example.com)"
        )
        repositories_cfg = cfg.get("oai_repositories", DEFAULT_REPOSITORIES)
        self.repositories: List[Dict[str, Any]] = repositories_cfg

        self.db = Database(self.db_path)
        self.stats = ProgressStats()
        self.rate_limiter: RateLimiter
        self._shutdown: asyncio.Event

    def _make_session(self) -> aiohttp.ClientSession:
        headers = {
            "User-Agent": self.user_agent,
            "Accept": "application/xml,text/xml,*/*;q=0.8",
        }
        timeout = aiohttp.ClientTimeout(total=self.timeout)
        return aiohttp.ClientSession(headers=headers, timeout=timeout)

    async def _fetch_xml(
        self, session: aiohttp.ClientSession, url: str
    ) -> Optional[ET.Element]:
        """获取 OAI-PMH XML 并返回解析后的根元素。"""

        @retry_async(
            max_retries=self.retry_times,
            delay=self.retry_delay,
            exceptions=(aiohttp.ClientError, asyncio.TimeoutError),
        )
        async def _get() -> Optional[ET.Element]:
            await self.rate_limiter.acquire()
            async with session.get(url) as resp:
                if resp.status != 200:
                    raise aiohttp.ClientResponseError(
                        resp.request_info, resp.history, status=resp.status
                    )
                text = await resp.text(errors="replace")
                try:
                    return ET.fromstring(text)
                except ET.ParseError as exc:
                    logger.warning("XML parse error for %s: %s", url, exc)
                    return None

        try:
            return await _get()
        except Exception as exc:
            logger.error("Failed to fetch %s: %s", url, exc)
            return None

    def _build_url(
        self, base_url: str, verb: str, token: Optional[str] = None,
        metadata_prefix: str = "oai_dc", set_spec: Optional[str] = None,
    ) -> str:
        if token:
            params = {"verb": verb, "resumptionToken": token}
        else:
            params = {"verb": verb, "metadataPrefix": metadata_prefix}
            if set_spec:
                params["set"] = set_spec
        return f"{base_url}?{urlencode(params)}"

    def _parse_records(
        self, root: ET.Element, repo_name: str
    ) -> Tuple[List[Dict[str, Any]], Optional[str]]:
        """从 OAI-PMH ListRecords 响应中提取记录列表和 resumptionToken。"""
        records = []

        # 检查 OAI-PMH 错误
        error = root.find(f"{{{NS['oai']}}}error")
        if error is not None:
            code = error.get("code", "")
            logger.warning("OAI error [%s]: %s", code, error.text)
            return records, None

        list_records = root.find(f"{{{NS['oai']}}}ListRecords")
        if list_records is None:
            return records, None

        for record_el in list_records.findall(f"{{{NS['oai']}}}record"):
            # 跳过已删除的记录
            header = record_el.find(f"{{{NS['oai']}}}header")
            if header is not None and header.get("status") == "deleted":
                continue
            rec = OAIRecord(record_el, repo_name)
            d = rec.to_dict()
            if d.get("title") and d.get("detail_url"):
                records.append(d)

        # 下一页的 resumptionToken
        token_el = list_records.find(f"{{{NS['oai']}}}resumptionToken")
        token: Optional[str] = None
        if token_el is not None and token_el.text and token_el.text.strip():
            token = token_el.text.strip()

        return records, token

    async def _harvest_repository(
        self, session: aiohttp.ClientSession, repo: Dict[str, Any]
    ) -> int:
        """采集单个仓库的所有记录，返回实际入库数量。"""
        name = repo["name"]
        base_url = repo["base_url"]
        metadata_prefix = repo.get("metadata_prefix", "oai_dc")
        set_spec = repo.get("set_spec")
        saved = 0

        logger.info("开始采集仓库: %s (%s)", name, base_url)

        # 先调用 Identify 接口，仅用于日志，不覆盖配置中的仓库名
        ident_url = f"{base_url}?verb=Identify"
        root = await self._fetch_xml(session, ident_url)
        if root is not None:
            repo_name_el = root.find(f".//{{{NS['oai']}}}repositoryName")
            if repo_name_el is not None and repo_name_el.text:
                logger.info("  OAI仓库名: %s", repo_name_el.text.strip())

        # 断点续爬：从上次保存的 resumption token 继续
        saved_token = self.db.load_oai_cursor(base_url)
        if saved_token:
            logger.info("  从上次断点继续（token 已保存）")
        token: Optional[str] = saved_token
        page = 0

        while not self._shutdown.is_set():
            if self.db.count_records() >= self.max_records:
                logger.info("已达到目标记录数 %d，停止采集", self.max_records)
                self._shutdown.set()
                break

            url = self._build_url(base_url, "ListRecords", token, metadata_prefix, set_spec)
            root = await self._fetch_xml(session, url)

            if root is None:
                logger.warning("[%s] 第 %d 页获取失败，跳过", name, page)
                break

            records, next_token = self._parse_records(root, name)
            page += 1

            batch_saved = 0
            for record in records:
                if self.db.insert_paper(record):
                    saved += 1
                    batch_saved += 1
                    await self.stats.inc("records_saved")
                    total_saved = self.stats.records_saved
                    if total_saved % self.status_interval == 0:
                        logger.info("进度: %s", self.stats.summary())

            logger.debug("[%s] 第 %d 页: 解析 %d 条，入库 %d 条，token=%s",
                         name, page, len(records), batch_saved,
                         "有" if next_token else "无")

            token = next_token
            # 保存断点，方便下次续爬
            self.db.save_oai_cursor(base_url, token)

            if token is None:
                self.db.clear_oai_cursor(base_url)
                logger.info("[%s] 采集完毕，共入库 %d 条", name, saved)
                break

        return saved

    async def run(self) -> None:
        self.rate_limiter = RateLimiter(rate=1.0 / self.delay)
        self.stats = ProgressStats()
        self._shutdown = asyncio.Event()

        self.db.connect()
        logger.info("OAI-PMH 采集器启动，目标 %d 条记录", self.max_records)
        logger.info("共 %d 个仓库", len(self.repositories))

        async with self._make_session() as session:
            for repo in self.repositories:
                if self._shutdown.is_set():
                    break
                count = await self._harvest_repository(session, repo)
                total = self.db.count_records()
                logger.info("仓库 [%s] 完成，入库 %d 条 | 总计 %d 条",
                            repo["name"], count, total)

        logger.info("所有仓库采集完成。最终统计: %s", self.stats.summary())
        logger.info("数据库: %d 条 | 含 PDF URL: %d 条",
                    self.db.count_records(), self.db.count_with_pdf())

        logger.info("正在导出数据...")
        exported = self.db.export_all(self.output_dir, self.export_formats)
        for fmt, path in exported.items():
            logger.info("已导出 %s → %s", fmt.upper(), path)

        self.db.close()
