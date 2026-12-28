from datetime import datetime
# from typing import List, Optional
# from typing import Annotated, List, Optional
from typing import Annotated, List, Literal, Optional

# from pydantic import BaseModel
from pydantic import BaseModel, Field


Counter = Annotated[int, Field(strict=True, ge=0, le=0xFFFFFFFF)]


class ECGWindowStatus(BaseModel):
    boot_id: Counter
    buffer_samples: Counter
    window_samples: Annotated[int, Field(strict=True, gt=0, le=10000)]
    gaps: Counter
    leads: Counter
    adc_zero: Counter
    adc_max: Counter
    flat: Counter
    invalid: Counter
    busy: Counter
    stream_drop: Counter
    rejected: Counter
    clip_rejected: Counter = 0
    completed: Counter | None = None
    interrupted: Counter | None = None
    queued: Counter
    skipped: Counter
    acquiring: bool
    inference_enabled: bool


class TelemetryPayload(BaseModel):
    device_code: str
    timestamp: datetime
    heart_rate: Optional[float] = None
    pulse_state: Literal["no_contact", "acquiring", "valid", "lost", "unavailable"] | None = None
    spo2: Optional[float] = None
    systolic_bp: Optional[float] = None
    diastolic_bp: Optional[float] = None
    body_temp: Optional[float] = None
    ecg_value: Optional[float] = None
    signal_quality: Optional[float] = None
    battery_level: Optional[float] = None
    ai_status: Optional[ECGWindowStatus] = None


class ECGPayload(BaseModel):
    device_code: str
    timestamp: datetime
    sampling_rate: int
    samples: List[float]
    boot_id: Counter | None = None
    first_sample: Counter | None = None
