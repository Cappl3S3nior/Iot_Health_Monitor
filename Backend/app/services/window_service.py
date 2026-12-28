"""Validate and persist a complete ECG window as one idempotent MQTT event."""

import base64
import struct
from datetime import datetime, timezone
from typing import Literal
from pydantic import BaseModel, ConfigDict, Field, model_validator
from sqlalchemy.orm import Session
from app.models.prediction import Prediction
from app.models.device import Device
from app.models.ecg_exam import ECGExam
# from sqlalchemy import or_
from sqlalchemy import or_, func
from app.services.exam_clock import exam_clock
from app.services.device_service import get_or_create_device

LABELS = ("Normal", "AFib", "Premature")


class WindowClipping(BaseModel):
    """Experimental Live policy for 2500 ADC samples at 250 Hz."""

    model_config = ConfigDict(extra="forbid", strict=True)
    adc_max: int = Field(ge=0, le=87)
    longest_run: int = Field(ge=0, le=8)
    clipped_near_r: int = Field(ge=0, le=87)
    r_near_clip: int = Field(ge=0, le=50)
    radius_samples: int = Field(ge=10, le=10)


class WindowPayload(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True, allow_inf_nan=False)
    device_code: str = Field(pattern=r"^[a-zA-Z0-9_-]{1,50}$")
    window_id: str = Field(pattern=r"^[0-9a-f]{8}-[0-9]{1,10}$")
    end_ms: int = Field(ge=1704067200000, le=4102444800000)
    model: str = Field(pattern=r"^dual-v1-[a-f0-9]{12}$")
    label: Literal["Normal", "AFib", "Premature"]
    af: float = Field(ge=0, le=1)
    ect: float = Field(ge=0, le=1)
    peaks: int = Field(ge=4, le=50)
    duration_us: int = Field(ge=0, le=60000000)
    fixture: int = Field(ge=-1, le=2)
    verified: bool | None
    # Missing on older firmware and Replay. Unknown quality must stay unknown.
    clipping: WindowClipping | None = None
    samples_f32: str = Field(min_length=13336, max_length=13336)

    @model_validator(mode="after")
    def validate_window(self):
        if (self.fixture == -1) != (self.verified is None):
            raise ValueError(
                "Replay requires a verification result. Live data cannot have one."
            )
        c = self.clipping
        if c is not None:
            if self.fixture != -1:
                raise ValueError("Replay cannot include ADC clipping statistics")
            if (
                c.longest_run > c.adc_max
                or bool(c.longest_run) != bool(c.adc_max)
                or c.clipped_near_r > c.adc_max
                or c.r_near_clip > self.peaks
                or bool(c.r_near_clip) != bool(c.clipped_near_r)
            ):
                raise ValueError("Inconsistent clipping statistics")
        raw = base64.b64decode(self.samples_f32, validate=True)
        if len(raw) != 10000:
            raise ValueError("Expected 2500 float32 samples")
        samples = struct.unpack("<2500f", raw)
        if not all(-1e6 < x < 1e6 for x in samples) or min(samples) == max(samples):
            raise ValueError("Invalid ECG samples")
        return self

    def event(self):
        return {
            **self.model_dump(),
            "start_ms": self.end_ms - 10000,
            "sampling_rate": 250,
            "source": "replay" if self.fixture >= 0 else "live",
            "reference": LABELS[self.fixture] if self.fixture >= 0 else None,
        }


# def save_window(db: Session, topic: str, data: dict):
def exam_counts(db, device_id, exam_id=None):
    """Counts across all pages, including windows saved before clock alignment."""
    key = Prediction.meta["exam_id"].as_integer()
    aligned = Prediction.meta["aligned_start_ms"].as_string()
    query = db.query(key, func.count(Prediction.id), func.count(aligned)).filter(
        Prediction.device_id == device_id, key.isnot(None),
        Prediction.meta["source"].as_string() == "live")
    if exam_id is not None:
        query = query.filter(key == exam_id)
    return {eid: {"window_count": count, "legacy_count": count - checked}
            for eid, count, checked in query.group_by(key)}


def save_window(db: Session, topic: str, data: dict, *, received_ms: int | None = None):
    w = WindowPayload.model_validate(data)
    if topic != f"healthcare/{w.device_code}/prediction":
        raise ValueError("Device and topic differ")
    device = get_or_create_device(db, w.device_code)
    # Serialize duplicate QoS 1 deliveries for this device, including across workers.
    db.query(Device).filter(Device.id == device.id).with_for_update().one()
    ts = datetime.fromtimestamp(w.end_ms / 1000, tz=timezone.utc)
    found = (
        db.query(Prediction.id)
        .filter(
            Prediction.device_id == device.id,
            Prediction.ts == ts,
            Prediction.meta["window_id"].as_string() == w.window_id,
        )
        .first()
    )
    if found:
        db.rollback()
        return None
    event = w.event()
    if w.fixture == -1:
        # Match by acquisition time, including delayed packets after the exam closes.
        # Never attach a replay or a window straddling a patient change.
        # exam = (db.query(ECGExam.id).filter(
            # ECGExam.device_id == device.id,
            # ECGExam.started_ms <= event["start_ms"],
            # or_(ECGExam.ended_ms.is_(None), ECGExam.ended_ms >= w.end_ms),
        # ).order_by(ECGExam.started_ms.desc()).first())
        # if exam:
            # event["exam_id"] = exam.id
        # Direct imports already use the exam clock. Every MQTT prediction
        # must have matching ECG observations, even when the offset seems small.
        start, end = event["start_ms"], w.end_ms
        if received_ms is not None:
            match = exam_clock.align(w.device_code, w.window_id, start, end, received_ms)
            event["received_ms"] = received_ms
            if match is None:
                event["clock_state"] = "unverified"
            else:
                start += match.offset_ms
                end += match.offset_ms
                event.update(clock_state="aligned", clock_offset_ms=match.offset_ms,
                             clock_margin_ms=match.margin_ms, aligned_start_ms=start,
                             aligned_end_ms=end)
                start -= match.margin_ms
                end += match.margin_ms
        if event.get("clock_state") != "unverified":
            matches = (db.query(ECGExam.id).filter(
                ECGExam.device_id == device.id,
                ECGExam.started_ms <= start,
                or_(ECGExam.ended_ms.is_(None), ECGExam.ended_ms >= end),
            ).limit(2).all())
            if len(matches) == 1:
                event["exam_id"] = matches[0].id
    db.add(
        Prediction(
            device_id=device.id,
            ts=ts,
            model_name=w.model,
            risk_label=w.label,
            meta=event,
        )
    )
    # db.commit()
    # return {"type": "prediction", "device_code": w.device_code, "data": event}
    if "exam_id" in event:
        db.flush()
        counts = exam_counts(db, device.id, event["exam_id"])
        # Include the current total on the socket only, never freeze it in JSON.
        event = {**event, **counts[event["exam_id"]]}
    db.commit()
    return {"type": "prediction", "device_code": w.device_code, "data": event}
