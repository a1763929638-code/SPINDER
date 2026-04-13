"""
OATD 搜索结果页和论文详情页的 HTML 解析器。
采用多级回退策略，应对不同页面结构变化。
"""

import logging
import re
from typing import Any, Dict, List, Optional
from urllib.parse import quote, urljoin, urlparse

from bs4 import BeautifulSoup, Tag

logger = logging.getLogger("oatd.parser")


class OATDSearchParser:
    """解析 OATD 搜索结果页，提取论文列表和总数。"""

    # 按优先级依次尝试的 CSS 选择器
    _RESULT_SELECTORS = [
        {"name": "p", "class_": "result"},
        {"name": "div", "class_": "result"},
        {"name": "li", "class_": "result"},
        {"name": "div", "class_": "record"},
    ]

    def parse_search_page(self, html: str, base_url: str) -> List[Dict[str, Any]]:
        soup = BeautifulSoup(html, "lxml")
        results: List[Dict[str, Any]] = []

        # 定位结果容器
        container = (
            soup.find("div", id="searchResultContainer")
            or soup.find("div", id="results")
            or soup.find("div", class_=re.compile(r"results?"))
            or soup.body
        )
        if container is None:
            logger.warning("No result container found on search page")
            return results

        # 先尝试结构化选择器
        items: List[Tag] = []
        for sel in self._RESULT_SELECTORS:
            found = container.find_all(**sel)
            if found:
                items = found
                logger.debug("Found %d results using selector %s", len(found), sel)
                break

        # 回退：通过 handle 链接分组
        if not items:
            items = self._extract_by_links(container)

        for item in items:
            record = self._parse_item(item, base_url)
            if record:
                results.append(record)

        logger.debug("Parsed %d records from search page", len(results))
        return results

    # ------------------------------------------------------------------
    def _extract_by_links(self, container: Tag) -> List[Tag]:
        """回退策略：查找指向 OATD 记录或 handle.net 的链接。"""
        links = container.find_all(
            "a", href=re.compile(r"(oatd\.org/oatd/record|hdl\.handle\.net|handle\.net/)")
        )
        seen: set = set()
        items: List[Tag] = []
        for link in links:
            href = link.get("href", "")
            if href not in seen:
                seen.add(href)
                parent = link.find_parent(["p", "div", "li", "tr", "article"])
                if parent:
                    items.append(parent)
        return items

    def _parse_item(self, item: Tag, base_url: str) -> Optional[Dict[str, Any]]:
        record: Dict[str, Any] = {}

        # ---- 标题与 URL ----
        title_link = item.find(
            "a",
            href=re.compile(r"(oatd\.org/oatd/record|hdl\.handle\.net|handle\.net/)"),
        ) or item.find("a")

        if not title_link:
            return None

        record["title"] = title_link.get_text(strip=True)
        href = title_link.get("href", "")

        if not href:
            return None

        # 统一转换为绝对 OATD 记录 URL
        if "oatd.org/oatd/record" in href or href.startswith("/oatd/record"):
            record["detail_url"] = href if href.startswith("http") else urljoin(base_url, href)
        elif "hdl.handle.net" in href or "handle.net" in href:
            handle = self._handle_from_url(href)
            if handle:
                record["detail_url"] = f"{base_url}/oatd/record?record={handle}"
            record["external_url"] = href
        else:
            record["detail_url"] = urljoin(base_url, href)

        if not record.get("detail_url"):
            return None

        # ---- 从文本提取补充元数据 ----
        full_text = item.get_text(" ", strip=True)
        year_m = re.search(r"\b(19|20)\d{2}\b", full_text)
        if year_m:
            record["year"] = year_m.group(0)

        # 从剩余文本提取摘要片段
        snippet = full_text.replace(record["title"], "", 1).strip()
        if snippet:
            record["abstract_snippet"] = snippet[:500]

        return record

    @staticmethod
    def _handle_from_url(url: str) -> Optional[str]:
        """将 hdl.handle.net/PREFIX/SUFFIX 转换为 URL 编码的 'handle:PREFIX/SUFFIX'。"""
        m = re.search(r"handle(?:\.net)?/(\d+(?:\.\d+)?/.+)", url)
        if m:
            path = m.group(1).rstrip("/")
            return quote(f"handle:{path}", safe="")
        return None

    # ------------------------------------------------------------------
    def get_total_results(self, html: str) -> Optional[int]:
        soup = BeautifulSoup(html, "lxml")
        text = soup.get_text(" ")
        for pattern in [
            r"(\d[\d,]+)\s+results?",
            r"of\s+([\d,]+)",
            r"(\d[\d,]+)\s+thes[ie]s",
        ]:
            m = re.search(pattern, text, re.IGNORECASE)
            if m:
                try:
                    return int(m.group(1).replace(",", ""))
                except ValueError:
                    pass
        return None


class OATDRecordParser:
    """解析 OATD 论文详情页，提取完整元数据。"""

    def parse_record_page(self, html: str, detail_url: str = "") -> Dict[str, Any]:
        soup = BeautifulSoup(html, "lxml")
        record: Dict[str, Any] = {"detail_url": detail_url}

        content = (
            soup.find("div", id="record")
            or soup.find("div", class_="record")
            or soup.find("div", id="content")
            or soup.find("main")
            or soup.body
        )
        if content is None:
            return record

        # 策略一：定义列表 <dl><dt><dd>
        dl = content.find("dl")
        if dl:
            self._from_dl(dl, record)

        # 策略二：带 <b>/<strong> 标签的段落
        if not record.get("title"):
            self._from_labeled_paragraphs(content, record)

        # 策略三：表格行
        if not record.get("title"):
            self._from_table(content, record)

        # 策略四：标题 + 段落
        if not record.get("title"):
            self._from_headings(soup, record)

        # 始终尝试查找 PDF 链接
        if not record.get("pdf_url"):
            self._find_pdf_url(content, record)

        # 去除所有字符串字段的首尾空白
        for key, val in record.items():
            if isinstance(val, str):
                record[key] = val.strip()

        return record

    # ------------------------------------------------------------------
    def _map_label(self, label: str, value: str, record: dict) -> None:
        """将元数据标签和值映射到 record 字典。"""
        label = label.lower().strip().rstrip(":").strip()

        if re.search(r"title|名称|标题", label):
            record.setdefault("title", value)
        elif re.search(r"author|creator|作者", label):
            record.setdefault("author", value)
        elif re.search(r"institution|university|college|school|机构|学校", label):
            record.setdefault("institution", value)
        elif re.search(r"date|year|issued|年份", label):
            m = re.search(r"\b(19|20)\d{2}\b", value)
            if m:
                record.setdefault("year", m.group(0))
        elif re.search(r"abstract|description|摘要|内容", label):
            record.setdefault("abstract", value)
        elif re.search(r"subject|keyword|关键词|主题", label):
            record.setdefault("keywords", value)
        elif re.search(r"type|degree|学位", label):
            record.setdefault("degree_type", value)
        elif re.search(r"identifier|uri|url|handle", label):
            if value.endswith(".pdf") or "pdf" in value.lower():
                record.setdefault("pdf_url", value)
            elif "handle" in value.lower():
                record.setdefault("handle_url", value)
        elif re.search(r"language|语言", label):
            record.setdefault("language", value)

    def _from_dl(self, dl: Tag, record: dict) -> None:
        dts = dl.find_all("dt")
        dds = dl.find_all("dd")
        for dt, dd in zip(dts, dds):
            label = dt.get_text(strip=True)
            value = dd.get_text(" ", strip=True)
            self._map_label(label, value, record)
            # Also check links inside dd for PDF
            for a in dd.find_all("a", href=True):
                href = a["href"]
                if href.lower().endswith(".pdf") or "pdf" in href.lower():
                    record.setdefault("pdf_url", href)  # 从 <dd> 内链接中提取 PDF URL

    def _from_labeled_paragraphs(self, content: Tag, record: dict) -> None:
        for tag in content.find_all(["p", "div", "span"]):
            bold = tag.find(["b", "strong"])
            if not bold:
                continue
            label = bold.get_text(strip=True)
            bold_copy = bold.extract()  # remove to isolate value
            value = tag.get_text(" ", strip=True)
            bold.insert_before(bold_copy)  # restore DOM
            self._map_label(label, value, record)

    def _from_table(self, content: Tag, record: dict) -> None:
        for table in content.find_all("table"):
            for row in table.find_all("tr"):
                cells = row.find_all(["td", "th"])
                if len(cells) >= 2:
                    label = cells[0].get_text(strip=True)
                    value = cells[1].get_text(" ", strip=True)
                    self._map_label(label, value, record)

    def _from_headings(self, soup: BeautifulSoup, record: dict) -> None:
        title_tag = soup.find("title")
        if title_tag:
            text = re.sub(r"^OATD:\s*", "", title_tag.get_text(strip=True))
            if text:
                record.setdefault("title", text)
        h1 = soup.find("h1")
        if h1:
            record.setdefault("title", h1.get_text(strip=True))

    def _find_pdf_url(self, content: Tag, record: dict) -> None:
        pdf_keywords_text = re.compile(
            r"pdf|download|full.?text|open.?access|view", re.IGNORECASE
        )
        for a in content.find_all("a", href=True):
            href: str = a["href"]
            link_text = a.get_text(strip=True)
            if (
                href.lower().endswith(".pdf")
                or "pdf" in href.lower()
                or pdf_keywords_text.search(link_text)
            ):
                record["pdf_url"] = href
                return
