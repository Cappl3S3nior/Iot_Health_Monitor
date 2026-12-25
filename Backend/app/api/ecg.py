from fastapi import APIRouter, Depends
from fastapi.encoders import jsonable_encoder
from sqlalchemy.orm import Session

from app.db import get_db
from app.models.device import Device
from app.models.ecg_packet import ECGPacket
from app.services.ecg_units import ecg_sample_fields

router = APIRouter(prefix="/ecg", tags=["ecg"])


@router.get("/latest/{device_code}")
def get_latest_ecg(device_code: str, db: Session = Depends(get_db)):
    device = db.query(Device).filter(Device.device_code == device_code).first()
    if not device:
        return {"error": "device not found"}

    row = (
        db.query(ECGPacket)
        .filter(ECGPacket.device_id == device.id)
        .order_by(ECGPacket.ts.desc())
        .first()
    )
    if row is None:
        return None
    return {**jsonable_encoder(row), **ecg_sample_fields(row.samples)}
