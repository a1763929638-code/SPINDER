"""
情感标注系统的 SQLite 数据库操作层，提供文件注册、标注 CRUD 及结构化导出。
"""

import json
import logging
import sqlite3
import uuid
from datetime import datetime
from pathlib import Path
from typing import Any, Dict, List, Optional

logger = logging.getLogger("annotation.db")

SCHEMA = """
CREATE TABLE IF NOT EXISTS media_files (
    id              TEXT PRIMARY KEY,
    filename        TEXT NOT NULL,        -- 磁盘存储文件名（UUID）
    original_name   TEXT NOT NULL,        -- 原始上传文件名
    media_type      TEXT NOT NULL,        -- 'audio' 或 'video'
    file_size       INTEGER NOT NULL,
    duration        REAL,
    uploaded_at     TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS annotations (
    id              TEXT PRIMARY KEY,
    file_id         TEXT NOT NULL REFERENCES media_files(id),
    annotator_id    TEXT NOT NULL DEFAULT 'anonymous',
    emotion         TEXT NOT NULL,
    emotion_label   TEXT NOT NULL,
    start_time      REAL NOT NULL,
    end_time        REAL NOT NULL,
    confidence      REAL NOT NULL DEFAULT 1.0,
    intensity       TEXT NOT NULL DEFAULT 'medium',
    notes           TEXT NOT NULL DEFAULT '',
    created_at      TEXT NOT NULL,
    updated_at      TEXT NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_ann_file_id ON annotations(file_id);
CREATE INDEX IF NOT EXISTS idx_ann_emotion  ON annotations(emotion);
"""


class AnnotationDB:
    def __init__(self, db_path: str) -> None:
        self.db_path = db_path
        Path(db_path).parent.mkdir(parents=True, exist_ok=True)
        self._conn: Optional[sqlite3.Connection] = None

    def connect(self) -> None:
        self._conn = sqlite3.connect(self.db_path, check_same_thread=False)
        self._conn.row_factory = sqlite3.Row
        self._conn.execute("PRAGMA journal_mode=WAL")
        self._conn.executescript(SCHEMA)
        self._conn.commit()

    def close(self) -> None:
        if self._conn:
            self._conn.close()

    def _now(self) -> str:
        return datetime.utcnow().isoformat() + "Z"

    # ------------------------------------------------------------------
    # Media files
    # ------------------------------------------------------------------
    def insert_file(
        self,
        filename: str,
        original_name: str,
        media_type: str,
        file_size: int,
        duration: Optional[float] = None,
    ) -> str:
        file_id = str(uuid.uuid4())
        assert self._conn
        self._conn.execute(
            """INSERT INTO media_files
               (id, filename, original_name, media_type, file_size, duration, uploaded_at)
               VALUES (?, ?, ?, ?, ?, ?, ?)""",
            (file_id, filename, original_name, media_type, file_size, duration, self._now()),
        )
        self._conn.commit()
        return file_id

    def get_file(self, file_id: str) -> Optional[Dict[str, Any]]:
        assert self._conn
        cur = self._conn.execute(
            "SELECT * FROM media_files WHERE id = ?", (file_id,)
        )
        row = cur.fetchone()
        if row is None:
            return None
        d = dict(row)
        d["annotation_count"] = self._annotation_count(file_id)
        return d

    def list_files(self) -> List[Dict[str, Any]]:
        assert self._conn
        cur = self._conn.execute("SELECT * FROM media_files ORDER BY uploaded_at DESC")
        rows = [dict(r) for r in cur.fetchall()]
        for r in rows:
            r["annotation_count"] = self._annotation_count(r["id"])
        return rows

    def update_file_duration(self, file_id: str, duration: float) -> None:
        assert self._conn
        self._conn.execute(
            "UPDATE media_files SET duration = ? WHERE id = ?", (duration, file_id)
        )
        self._conn.commit()

    def delete_file(self, file_id: str) -> bool:
        assert self._conn
        cur = self._conn.execute("DELETE FROM media_files WHERE id = ?", (file_id,))
        self._conn.execute("DELETE FROM annotations WHERE file_id = ?", (file_id,))
        self._conn.commit()
        return cur.rowcount > 0

    # ------------------------------------------------------------------
    # Annotations
    # ------------------------------------------------------------------
    def insert_annotation(
        self,
        file_id: str,
        annotator_id: str,
        emotion: str,
        emotion_label: str,
        start_time: float,
        end_time: float,
        confidence: float,
        intensity: str,
        notes: str,
    ) -> str:
        ann_id = str(uuid.uuid4())
        now = self._now()
        assert self._conn
        self._conn.execute(
            """INSERT INTO annotations
               (id, file_id, annotator_id, emotion, emotion_label,
                start_time, end_time, confidence, intensity, notes, created_at, updated_at)
               VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
            (
                ann_id, file_id, annotator_id, emotion, emotion_label,
                start_time, end_time, confidence, intensity, notes, now, now,
            ),
        )
        self._conn.commit()
        return ann_id

    def get_annotation(self, ann_id: str) -> Optional[Dict[str, Any]]:
        assert self._conn
        cur = self._conn.execute("SELECT * FROM annotations WHERE id = ?", (ann_id,))
        row = cur.fetchone()
        if row is None:
            return None
        d = dict(row)
        d["duration"] = round(d["end_time"] - d["start_time"], 3)
        return d

    def list_annotations(self, file_id: str) -> List[Dict[str, Any]]:
        assert self._conn
        cur = self._conn.execute(
            "SELECT * FROM annotations WHERE file_id = ? ORDER BY start_time",
            (file_id,),
        )
        rows = []
        for r in cur.fetchall():
            d = dict(r)
            d["duration"] = round(d["end_time"] - d["start_time"], 3)
            rows.append(d)
        return rows

    def update_annotation(self, ann_id: str, updates: Dict[str, Any]) -> bool:
        assert self._conn
        allowed = {"emotion", "emotion_label", "start_time", "end_time",
                   "confidence", "intensity", "notes"}
        fields = {k: v for k, v in updates.items() if k in allowed and v is not None}
        if not fields:
            return False
        fields["updated_at"] = self._now()
        set_clause = ", ".join(f"{k} = ?" for k in fields)
        values = list(fields.values()) + [ann_id]
        cur = self._conn.execute(
            f"UPDATE annotations SET {set_clause} WHERE id = ?", values
        )
        self._conn.commit()
        return cur.rowcount > 0

    def delete_annotation(self, ann_id: str) -> bool:
        assert self._conn
        cur = self._conn.execute("DELETE FROM annotations WHERE id = ?", (ann_id,))
        self._conn.commit()
        return cur.rowcount > 0

    def _annotation_count(self, file_id: str) -> int:
        assert self._conn
        cur = self._conn.execute(
            "SELECT COUNT(*) FROM annotations WHERE file_id = ?", (file_id,)
        )
        row = cur.fetchone()
        return row[0] if row else 0

    # ------------------------------------------------------------------
    # Export
    # ------------------------------------------------------------------
    def export_file_annotations(self, file_id: str) -> Optional[Dict[str, Any]]:
        """Build a full structured JSON export for one media file."""
        file_info = self.get_file(file_id)
        if file_info is None:
            return None

        annotations = self.list_annotations(file_id)
        annotators = list({a["annotator_id"] for a in annotations})

        # Compute statistics
        emotion_duration: Dict[str, float] = {}
        for ann in annotations:
            d = ann["end_time"] - ann["start_time"]
            emotion_duration[ann["emotion"]] = emotion_duration.get(ann["emotion"], 0) + d

        total_annotated = sum(emotion_duration.values())
        file_duration = file_info.get("duration")

        stats: Dict[str, Any] = {
            "total_annotations": len(annotations),
            "annotated_duration_seconds": round(total_annotated, 3),
            "annotators": annotators,
            "emotion_distribution": {
                k: round(v, 3) for k, v in sorted(emotion_duration.items())
            },
        }
        if file_duration:
            stats["coverage_ratio"] = round(total_annotated / file_duration, 4)

        return {
            "version": "1.0",
            "file_id": file_id,
            "filename": file_info["original_name"],
            "media_type": file_info["media_type"],
            "file_duration": file_duration,
            "exported_at": self._now(),
            "annotators": annotators,
            "annotations": annotations,
            "statistics": stats,
        }

    def export_all_annotations(self) -> Dict[str, Any]:
        """Export all files and their annotations."""
        files = self.list_files()
        results = []
        for f in files:
            data = self.export_file_annotations(f["id"])
            if data:
                results.append(data)
        return {
            "version": "1.0",
            "exported_at": self._now(),
            "total_files": len(results),
            "files": results,
        }
