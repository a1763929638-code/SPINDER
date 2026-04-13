"""
情感标注系统的 Pydantic 数据模型，定义 API 请求体和响应体结构。
"""

from __future__ import annotations

from datetime import datetime
from typing import Any, Dict, List, Optional

from pydantic import BaseModel, Field, validator


# ---------------------------------------------------------------------------
# 请求模型
# ---------------------------------------------------------------------------

class AnnotationCreate(BaseModel):
    file_id: str
    annotator_id: str = "anonymous"
    emotion: str
    start_time: float = Field(ge=0.0, description="片段开始时间（秒）")
    end_time: float = Field(ge=0.0, description="片段结束时间（秒）")
    confidence: float = Field(default=1.0, ge=0.0, le=1.0)
    intensity: str = Field(default="medium", description="情感强度：low | medium | high")
    notes: str = ""

    @validator("end_time")
    def end_after_start(cls, v: float, values: dict) -> float:
        if "start_time" in values and v <= values["start_time"]:
            raise ValueError("end_time 必须大于 start_time")
        return v

    @validator("intensity")
    def valid_intensity(cls, v: str) -> str:
        allowed = {"low", "medium", "high"}
        if v not in allowed:
            raise ValueError(f"intensity 必须为 {allowed} 之一")
        return v


class AnnotationUpdate(BaseModel):
    emotion: Optional[str] = None
    start_time: Optional[float] = Field(default=None, ge=0.0)
    end_time: Optional[float] = Field(default=None, ge=0.0)
    confidence: Optional[float] = Field(default=None, ge=0.0, le=1.0)
    intensity: Optional[str] = None
    notes: Optional[str] = None


# ---------------------------------------------------------------------------
# 响应模型
# ---------------------------------------------------------------------------

class AnnotationResponse(BaseModel):
    id: str
    file_id: str
    annotator_id: str
    emotion: str
    emotion_label: str
    start_time: float
    end_time: float
    duration: float
    confidence: float
    intensity: str
    notes: str
    created_at: str
    updated_at: str


class FileResponse(BaseModel):
    id: str
    filename: str
    original_name: str
    media_type: str           # "audio" 或 "video"
    file_size: int
    duration: Optional[float]
    annotation_count: int
    uploaded_at: str


class AnnotatedFileExport(BaseModel):
    version: str = "1.0"
    file_id: str
    filename: str
    media_type: str
    file_duration: Optional[float]
    exported_at: str
    annotators: List[str]
    annotations: List[Dict[str, Any]]
    statistics: Dict[str, Any]


class StatusResponse(BaseModel):
    status: str
    message: str
