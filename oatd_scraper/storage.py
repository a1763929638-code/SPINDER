"""
基于 SQLite 的论文数据存储。
提供断点续爬（进度检查点）、JSON/CSV 双格式导出功能。
"""

import csv
import json
import logging
import sqlite3
from datetime import datetime
from pathlib import Path
from typing import Any, Dict, List, Optional, Set

logger = logging.getLogger("oatd.storage")

SCHEMA_SQL = """
CREATE TABLE IF NOT EXISTS papers (
    id              INTEGER PRIMARY KEY AUTOINCREMENT,
    detail_url      TEXT    UNIQUE NOT NULL,
    external_url    TEXT,
    title           TEXT,
    author          TEXT,
    institution     TEXT,
    year            TEXT,
    abstract        TEXT,
    keywords        TEXT,
    degree_type     TEXT,
    language        TEXT,
    pdf_url         TEXT,
    handle_url      TEXT,
    scraped_at      TEXT    NOT NULL
);

CREATE TABLE IF NOT EXISTS search_progress (
    offset          INTEGER PRIMARY KEY,
    completed_at    TEXT    NOT NULL
);

CREATE TABLE IF NOT EXISTS failed_urls (
    url             TEXT    PRIMARY KEY,
    reason          TEXT,
    failed_at       TEXT    NOT NULL
);

CREATE TABLE IF NOT EXISTS oai_cursors (
    repo_url        TEXT    PRIMARY KEY,
    resumption_token TEXT,
    updated_at      TEXT    NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_papers_year        ON papers(year);
CREATE INDEX IF NOT EXISTS idx_papers_institution ON papers(institution);
CREATE INDEX IF NOT EXISTS idx_papers_pdf_url     ON papers(pdf_url);
"""


class Database:
    """SQLite 操作封装（每个异步任务使用同一实例）。"""

    def __init__(self, db_path: str) -> None:
        self.db_path = db_path
        Path(db_path).parent.mkdir(parents=True, exist_ok=True)
        self._conn: Optional[sqlite3.Connection] = None

    # ------------------------------------------------------------------
    def connect(self) -> None:
        self._conn = sqlite3.connect(self.db_path, check_same_thread=False)
        self._conn.row_factory = sqlite3.Row
        self._conn.execute("PRAGMA journal_mode=WAL")
        self._conn.execute("PRAGMA synchronous=NORMAL")
        self._conn.executescript(SCHEMA_SQL)
        self._conn.commit()
        logger.info("Database connected: %s", self.db_path)

    def close(self) -> None:
        if self._conn:
            self._conn.close()
            self._conn = None

    # ------------------------------------------------------------------
    def insert_paper(self, record: Dict[str, Any]) -> bool:
        """插入一条论文记录，已存在则跳过。返回 True 表示新插入，False 表示重复。"""
        assert self._conn is not None
        cols = [
            "detail_url", "external_url", "title", "author", "institution",
            "year", "abstract", "keywords", "degree_type", "language",
            "pdf_url", "handle_url", "scraped_at",
        ]
        values = {c: record.get(c) for c in cols}
        values["scraped_at"] = datetime.utcnow().isoformat()

        placeholders = ", ".join(f":{c}" for c in cols)
        col_names = ", ".join(cols)
        sql = (
            f"INSERT OR IGNORE INTO papers ({col_names}) "
            f"VALUES ({placeholders})"
        )
        try:
            cur = self._conn.execute(sql, values)
            self._conn.commit()
            return cur.rowcount == 1
        except sqlite3.Error as exc:
            logger.error("Failed to insert paper %s: %s", record.get("detail_url"), exc)
            return False

    def url_exists(self, detail_url: str) -> bool:
        assert self._conn is not None
        cur = self._conn.execute(
            "SELECT 1 FROM papers WHERE detail_url = ?", (detail_url,)
        )
        return cur.fetchone() is not None

    def count_records(self) -> int:
        assert self._conn is not None
        cur = self._conn.execute("SELECT COUNT(*) FROM papers")
        row = cur.fetchone()
        return row[0] if row else 0

    def count_with_pdf(self) -> int:
        assert self._conn is not None
        cur = self._conn.execute(
            "SELECT COUNT(*) FROM papers WHERE pdf_url IS NOT NULL AND pdf_url != ''"
        )
        row = cur.fetchone()
        return row[0] if row else 0

    # ------------------------------------------------------------------
    # 断点进度管理
    # ------------------------------------------------------------------
    def mark_search_offset_done(self, offset: int) -> None:
        assert self._conn is not None
        self._conn.execute(
            "INSERT OR REPLACE INTO search_progress (offset, completed_at) VALUES (?, ?)",
            (offset, datetime.utcnow().isoformat()),
        )
        self._conn.commit()

    def completed_offsets(self) -> Set[int]:
        assert self._conn is not None
        cur = self._conn.execute("SELECT offset FROM search_progress")
        return {row[0] for row in cur.fetchall()}

    def save_oai_cursor(self, repo_url: str, token: Optional[str]) -> None:
        assert self._conn
        self._conn.execute(
            "INSERT OR REPLACE INTO oai_cursors (repo_url, resumption_token, updated_at) VALUES (?, ?, ?)",
            (repo_url, token, datetime.utcnow().isoformat()),
        )
        self._conn.commit()

    def load_oai_cursor(self, repo_url: str) -> Optional[str]:
        assert self._conn
        cur = self._conn.execute(
            "SELECT resumption_token FROM oai_cursors WHERE repo_url = ?", (repo_url,)
        )
        row = cur.fetchone()
        return row[0] if row else None

    def clear_oai_cursor(self, repo_url: str) -> None:
        assert self._conn
        self._conn.execute("DELETE FROM oai_cursors WHERE repo_url = ?", (repo_url,))
        self._conn.commit()

    def log_failure(self, url: str, reason: str) -> None:
        assert self._conn is not None
        self._conn.execute(
            "INSERT OR REPLACE INTO failed_urls (url, reason, failed_at) VALUES (?, ?, ?)",
            (url, reason, datetime.utcnow().isoformat()),
        )
        self._conn.commit()

    # ------------------------------------------------------------------
    # 数据导出
    # ------------------------------------------------------------------
    def export_json(self, output_dir: str) -> str:
        assert self._conn is not None
        Path(output_dir).mkdir(parents=True, exist_ok=True)
        out_path = Path(output_dir) / f"oatd_papers_{datetime.now().strftime('%Y%m%d_%H%M%S')}.json"

        cur = self._conn.execute("SELECT * FROM papers ORDER BY id")
        rows = [dict(row) for row in cur.fetchall()]

        export = {
            "metadata": {
                "source": "https://oatd.org",
                "exported_at": datetime.utcnow().isoformat() + "Z",
                "total_records": len(rows),
                "records_with_pdf_url": sum(1 for r in rows if r.get("pdf_url")),
            },
            "records": rows,
        }

        with open(out_path, "w", encoding="utf-8") as f:
            json.dump(export, f, ensure_ascii=False, indent=2)

        logger.info("Exported %d records to JSON: %s", len(rows), out_path)
        return str(out_path)

    def export_csv(self, output_dir: str) -> str:
        assert self._conn is not None
        Path(output_dir).mkdir(parents=True, exist_ok=True)
        out_path = Path(output_dir) / f"oatd_papers_{datetime.now().strftime('%Y%m%d_%H%M%S')}.csv"

        cur = self._conn.execute("SELECT * FROM papers ORDER BY id")
        rows = cur.fetchall()

        if not rows:
            logger.warning("No records to export")
            return str(out_path)

        fieldnames = list(rows[0].keys())
        with open(out_path, "w", newline="", encoding="utf-8-sig") as f:
            writer = csv.DictWriter(f, fieldnames=fieldnames)
            writer.writeheader()
            for row in rows:
                writer.writerow(dict(row))

        logger.info("Exported %d records to CSV: %s", len(rows), out_path)
        return str(out_path)

    def export_all(self, output_dir: str, formats: List[str]) -> Dict[str, str]:
        results = {}
        if "json" in formats:
            results["json"] = self.export_json(output_dir)
        if "csv" in formats:
            results["csv"] = self.export_csv(output_dir)
        return results
