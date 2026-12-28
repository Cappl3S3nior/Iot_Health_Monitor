"""Device-specific ECG exam sessions and human readings of individual windows."""
from time import time_ns
from datetime import datetime, timezone
from typing import Annotated, Literal
from fastapi import APIRouter, Depends, HTTPException, Path, Response
from pydantic import BaseModel, ConfigDict, Field, StringConstraints, model_validator
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.db import get_db
from app.models.device import Device
from app.models.ecg_exam import ECGExam
from app.models.prediction import Prediction
from app.services.device_service import get_or_create_device
from app.services.window_service import exam_counts

router = APIRouter(prefix="/exams", tags=["ecg"])
Code = Annotated[str, Path(pattern=r"^[a-zA-Z0-9_-]{1,50}$")]


class Begin(BaseModel):
    model_config = ConfigDict(extra="forbid")
    patient_name: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1,
                                                   max_length=100, pattern=r"^[^\x00-\x1f\x7f]+$")]


class Beat(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    sample: int = Field(ge=0, lt=2500)
    symbol: Literal["N", "A", "V", "S", "F", "Q", "?"]


class Review(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    end_ms: int = Field(ge=1704067200000, le=4102444800000)
    label: Literal["Normal", "AFib", "Premature", "Uncertain"] | None
    beats: list[Beat] = Field(default_factory=list, max_length=64)
    revision: int = Field(ge=0, default=0)

    @model_validator(mode="after")
    def unique_samples(self):
        if len({b.sample for b in self.beats}) != len(self.beats):
            raise ValueError("Multiple marks for one beat")
        return self


@router.get("/{device_code}")
def list_exams(device_code: Code, response: Response, db: Session = Depends(get_db)):
    response.headers["Cache-Control"] = "no-store"
    exams = (db.query(ECGExam).join(Device).filter(Device.device_code == device_code)
             .order_by(ECGExam.id.desc()).all())
    # return [exam.public() for exam in exams]
    counts = exam_counts(db, exams[0].device_id) if exams else {}
    return [{**exam.public(), **counts.get(exam.id, {"window_count": 0, "legacy_count": 0})}
            for exam in exams]


@router.post("/{device_code}", status_code=201)
def begin(device_code: Code, body: Begin, db: Session = Depends(get_db)):
    try:
        device = get_or_create_device(db, device_code)
        db.query(Device).filter_by(id=device.id).with_for_update().one()
        if db.query(ECGExam).filter_by(device_id=device.id, ended_ms=None).first():
            raise HTTPException(409, "Đang có phiên đo trên thiết bị này.")
        exam = ECGExam(device_id=device.id, patient_name=body.patient_name,
                       started_ms=time_ns() // 1_000_000)
        db.add(exam)
        db.flush()
        # result = exam.public()
        result = dict(exam.public(), window_count=0, legacy_count=0)
        db.commit()
        return result
    except IntegrityError:
        db.rollback()
        raise HTTPException(409, "Thiết bị vừa được cập nhật. Hãy tải lại.")


@router.post("/{device_code}/{exam_id}/finish")
def finish(device_code: Code, exam_id: int, db: Session = Depends(get_db)):
    device = db.query(Device).filter_by(device_code=device_code).with_for_update().first()
    exam = device and db.query(ECGExam).filter_by(
        id=exam_id, device_id=device.id, ended_ms=None).first()
    if not exam:
        raise HTTPException(409, "Phiên đo đã kết thúc hoặc không tồn tại.")
    exam.ended_ms = time_ns() // 1_000_000
    # result = exam.public()
    counts = exam_counts(db, device.id, exam.id)
    result = {**exam.public(), **counts.get(exam.id, {"window_count": 0, "legacy_count": 0})}
    db.commit()
    return result


@router.put("/{device_code}/windows/{window_id}/review")
def review(device_code: Code, window_id: str, body: Review, db: Session = Depends(get_db)):
    # The MQTT identity includes the device, boot/sequence and original timestamp.
    row = (db.query(Prediction).join(Device).filter(
        Device.device_code == device_code,
        Prediction.meta["window_id"].as_string() == window_id,
        Prediction.ts == datetime.fromtimestamp(body.end_ms / 1000, tz=timezone.utc),
    ).with_for_update(of=Prediction).one_or_none())
    if not row:
        raise HTTPException(404, "Không tìm thấy cửa sổ ECG.")
    if body.revision != row.meta.get("review", {}).get("revision", 0):
        raise HTTPException(409, "Nhãn đã thay đổi ở tab khác. Tải lại để xem.")
    saved = dict(label=body.label, beats=[b.model_dump() for b in body.beats],
                 revision=body.revision + 1, updated_ms=time_ns() // 1_000_000)
    row.meta = {**row.meta, "review": saved}
    db.commit()
    return saved
