"""
情感标注系统 FastAPI 主应用。

接口列表：
  POST   /api/files/upload           上传音视频文件
  GET    /api/files                  获取所有文件列表
  GET    /api/files/{file_id}        获取文件元数据
  DELETE /api/files/{file_id}        删除文件及其所有标注
  GET    /media/{file_id}            流式播放媒体（支持 Range）

  POST   /api/annotations            新建标注
  GET    /api/annotations/{file_id}  获取文件的所有标注
  PUT    /api/annotations/{ann_id}   修改标注
  DELETE /api/annotations/{ann_id}   删除标注

  GET    /api/export/{file_id}       导出单文件标注（JSON 下载）
  GET    /api/export/all             导出全部标注（JSON 下载）

  GET    /                           标注 UI 首页
"""

import json
import logging
import os
import shutil
import uuid
from pathlib import Path
from typing import Any, Dict, List, Optional

import yaml
from fastapi import FastAPI, File, Form, HTTPException, Request, UploadFile
from fastapi.responses import FileResponse, JSONResponse, StreamingResponse
from fastapi.staticfiles import StaticFiles
from fastapi.templating import Jinja2Templates

from .database import AnnotationDB
from .models import AnnotationCreate, AnnotationUpdate, StatusResponse

logger = logging.getLogger("annotation.app")

# ---------------------------------------------------------------------------
# App factory
# ---------------------------------------------------------------------------

def create_app(config_path: str = "config.yaml") -> FastAPI:
    with open(config_path, encoding="utf-8") as f:
        config = yaml.safe_load(f)

    ann_cfg: Dict[str, Any] = config.get("annotation", {})
    upload_dir = Path(ann_cfg.get("upload_dir", "data/media"))
    output_dir = Path(ann_cfg.get("output_dir", "data/annotations"))
    db_path: str = ann_cfg.get("db_path", "data/annotation.db")
    max_size_mb: int = ann_cfg.get("max_file_size_mb", 500)
    allowed_ext: List[str] = ann_cfg.get(
        "allowed_extensions",
        [".mp3", ".wav", ".flac", ".ogg", ".m4a", ".mp4", ".avi", ".mov", ".mkv", ".webm"],
    )
    emotions: List[Dict[str, str]] = ann_cfg.get("emotions", [])

    upload_dir.mkdir(parents=True, exist_ok=True)
    output_dir.mkdir(parents=True, exist_ok=True)

    db = AnnotationDB(db_path)
    db.connect()

    app = FastAPI(
        title="Emotion Annotation System",
        description="Label emotions in audio/video files and export structured JSON.",
        version="1.0.0",
    )

    # Static files & templates
    _here = Path(__file__).parent
    app.mount("/static", StaticFiles(directory=str(_here / "static")), name="static")
    templates = Jinja2Templates(directory=str(_here / "templates"))

    # Expose config to templates
    app.state.emotions = emotions

    # -----------------------------------------------------------------------
    # UI
    # -----------------------------------------------------------------------

    @app.get("/", include_in_schema=False)
    async def index(request: Request):
        return templates.TemplateResponse(
            "index.html",
            {"request": request, "emotions": emotions, "config": ann_cfg},
        )

    # -----------------------------------------------------------------------
    # File upload & management
    # -----------------------------------------------------------------------

    @app.post("/api/files/upload")
    async def upload_file(file: UploadFile = File(...)):
        # Validate extension
        suffix = Path(file.filename or "").suffix.lower()
        if suffix not in allowed_ext:
            raise HTTPException(
                status_code=400,
                detail=f"Unsupported file type '{suffix}'. Allowed: {allowed_ext}",
            )

        # Check size
        content = await file.read()
        if len(content) > max_size_mb * 1024 * 1024:
            raise HTTPException(
                status_code=413,
                detail=f"File exceeds maximum size of {max_size_mb} MB",
            )

        # Determine media type
        audio_exts = {".mp3", ".wav", ".flac", ".ogg", ".m4a"}
        media_type = "audio" if suffix in audio_exts else "video"

        # Save to disk with UUID filename to avoid collisions
        stored_name = f"{uuid.uuid4()}{suffix}"
        dest = upload_dir / stored_name
        with open(dest, "wb") as f_out:
            f_out.write(content)

        # Register in DB
        file_id = db.insert_file(
            filename=stored_name,
            original_name=file.filename or stored_name,
            media_type=media_type,
            file_size=len(content),
        )
        logger.info("Uploaded %s → %s (file_id=%s)", file.filename, stored_name, file_id)

        return {"file_id": file_id, "filename": file.filename, "media_type": media_type}

    @app.get("/api/files")
    async def list_files():
        return db.list_files()

    @app.get("/api/files/{file_id}")
    async def get_file(file_id: str):
        info = db.get_file(file_id)
        if info is None:
            raise HTTPException(status_code=404, detail="File not found")
        return info

    @app.delete("/api/files/{file_id}")
    async def delete_file(file_id: str):
        info = db.get_file(file_id)
        if info is None:
            raise HTTPException(status_code=404, detail="File not found")
        path = upload_dir / info["filename"]
        if path.exists():
            path.unlink()
        db.delete_file(file_id)
        return {"status": "deleted"}

    @app.patch("/api/files/{file_id}/duration")
    async def update_duration(file_id: str, duration: float):
        """Called by the browser once it knows the media duration."""
        db.update_file_duration(file_id, duration)
        return {"status": "ok"}

    # -----------------------------------------------------------------------
    # Media streaming
    # -----------------------------------------------------------------------

    @app.get("/media/{file_id}")
    async def stream_media(file_id: str, request: Request):
        info = db.get_file(file_id)
        if info is None:
            raise HTTPException(status_code=404, detail="File not found")

        path = upload_dir / info["filename"]
        if not path.exists():
            raise HTTPException(status_code=404, detail="File missing from disk")

        suffix = path.suffix.lower()
        content_type_map = {
            ".mp3": "audio/mpeg",
            ".wav": "audio/wav",
            ".flac": "audio/flac",
            ".ogg": "audio/ogg",
            ".m4a": "audio/mp4",
            ".mp4": "video/mp4",
            ".avi": "video/x-msvideo",
            ".mov": "video/quicktime",
            ".mkv": "video/x-matroska",
            ".webm": "video/webm",
        }
        ct = content_type_map.get(suffix, "application/octet-stream")

        file_size = path.stat().st_size
        range_header = request.headers.get("Range")

        if range_header:
            # Support HTTP Range requests (required for <audio>/<video> seek)
            range_val = range_header.replace("bytes=", "")
            start_str, end_str = range_val.split("-")
            start = int(start_str)
            end = int(end_str) if end_str else file_size - 1
            end = min(end, file_size - 1)
            chunk_size = end - start + 1

            def iter_file():
                with open(path, "rb") as fp:
                    fp.seek(start)
                    remaining = chunk_size
                    while remaining > 0:
                        chunk = fp.read(min(65536, remaining))
                        if not chunk:
                            break
                        remaining -= len(chunk)
                        yield chunk

            return StreamingResponse(
                iter_file(),
                status_code=206,
                media_type=ct,
                headers={
                    "Content-Range": f"bytes {start}-{end}/{file_size}",
                    "Accept-Ranges": "bytes",
                    "Content-Length": str(chunk_size),
                },
            )

        return FileResponse(path, media_type=ct, headers={"Accept-Ranges": "bytes"})

    # -----------------------------------------------------------------------
    # Annotations CRUD
    # -----------------------------------------------------------------------

    @app.post("/api/annotations")
    async def create_annotation(body: AnnotationCreate):
        # Validate file exists
        if db.get_file(body.file_id) is None:
            raise HTTPException(status_code=404, detail="File not found")

        # Resolve emotion label
        emotion_label = next(
            (e["name"] for e in emotions if e["id"] == body.emotion),
            body.emotion,
        )

        ann_id = db.insert_annotation(
            file_id=body.file_id,
            annotator_id=body.annotator_id,
            emotion=body.emotion,
            emotion_label=emotion_label,
            start_time=body.start_time,
            end_time=body.end_time,
            confidence=body.confidence,
            intensity=body.intensity,
            notes=body.notes,
        )
        ann = db.get_annotation(ann_id)
        return ann

    @app.get("/api/annotations/{file_id}")
    async def list_annotations(file_id: str):
        if db.get_file(file_id) is None:
            raise HTTPException(status_code=404, detail="File not found")
        return db.list_annotations(file_id)

    @app.put("/api/annotations/{ann_id}")
    async def update_annotation(ann_id: str, body: AnnotationUpdate):
        updates = body.dict(exclude_none=True)
        if "emotion" in updates:
            updates["emotion_label"] = next(
                (e["name"] for e in emotions if e["id"] == updates["emotion"]),
                updates["emotion"],
            )
        ok = db.update_annotation(ann_id, updates)
        if not ok:
            raise HTTPException(status_code=404, detail="Annotation not found")
        return db.get_annotation(ann_id)

    @app.delete("/api/annotations/{ann_id}")
    async def delete_annotation(ann_id: str):
        ok = db.delete_annotation(ann_id)
        if not ok:
            raise HTTPException(status_code=404, detail="Annotation not found")
        return {"status": "deleted"}

    # -----------------------------------------------------------------------
    # Export
    # -----------------------------------------------------------------------

    @app.get("/api/export/{file_id}")
    async def export_file(file_id: str):
        data = db.export_file_annotations(file_id)
        if data is None:
            raise HTTPException(status_code=404, detail="File not found")
        fname = f"annotations_{file_id[:8]}.json"
        return JSONResponse(
            content=data,
            headers={"Content-Disposition": f'attachment; filename="{fname}"'},
        )

    @app.get("/api/export")
    async def export_all():
        data = db.export_all_annotations()
        return JSONResponse(
            content=data,
            headers={"Content-Disposition": 'attachment; filename="all_annotations.json"'},
        )

    # -----------------------------------------------------------------------
    # Utility
    # -----------------------------------------------------------------------

    @app.get("/api/emotions")
    async def get_emotions():
        return emotions

    @app.get("/api/health")
    async def health():
        total_files = len(db.list_files())
        return {"status": "ok", "total_files": total_files}

    return app
