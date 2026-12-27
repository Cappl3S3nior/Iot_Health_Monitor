from fastapi import APIRouter, Depends
from sqlalchemy.orm import Session

from app.db import get_db
from app.models.device import Device
from app.models.prediction import Prediction

router = APIRouter(prefix="/predictions", tags=["predictions"])


@router.get("/{device_code}/windows")
def get_windows(device_code: str, db: Session = Depends(get_db)):
    """Newest complete 10-second windows for history and reconnect."""
    rows = (
        db.query(Prediction.meta)
        .join(Device, Prediction.device_id == Device.id)
        .filter(Device.device_code == device_code,
                Prediction.model_name.like("dual-v1-%"),
                Prediction.meta["window_id"].as_string().isnot(None))
        .order_by(Prediction.ts.desc(), Prediction.id.desc())
        .limit(60)
        .all()
    )
    return [row[0] for row in rows]


@router.get("/{device_code}")
def get_predictions(device_code: str, db: Session = Depends(get_db)):
    device = db.query(Device).filter(Device.device_code == device_code).first()
    if not device:
        return {"error": "device not found"}

    rows = (
        db.query(Prediction)
        .filter(Prediction.device_id == device.id)
        .order_by(Prediction.ts.desc())
        .limit(100)
        .all()
    )
    return rows
