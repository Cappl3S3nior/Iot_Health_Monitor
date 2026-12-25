from app.config import settings

# Nominal ESP32-S3 ADC range at high attenuation and AD8232 reference circuit gain.
ESTIMATED_MV_PER_COUNT = 3100.0 / 4095 / 1100


def ecg_sample_fields(samples: list[float] | None) -> dict:
    calibrated = settings.ECG_MV_PER_COUNT
    scale = calibrated if calibrated is not None else ESTIMATED_MV_PER_COUNT
    return {
        "samples": samples,
        "samples_mv": None if samples is None else [sample * scale for sample in samples],
        "ecg_mv_estimated": calibrated is None,
    }


def ecg_value_fields(value: float | None) -> dict:
    calibrated = settings.ECG_MV_PER_COUNT
    scale = calibrated if calibrated is not None else ESTIMATED_MV_PER_COUNT
    return {
        "ecg_value": value,
        "ecg_value_mv": None if value is None else value * scale,
        "ecg_mv_estimated": calibrated is None,
    }
