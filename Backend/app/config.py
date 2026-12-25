from typing import Annotated

from pydantic import Field
from pydantic_settings import BaseSettings


class Settings(BaseSettings):
    APP_NAME: str = "IoT Health Monitor Backend"
    APP_HOST: str = "0.0.0.0"
    APP_PORT: int = 8000

    DB_HOST: str
    DB_PORT: int
    DB_NAME: str
    DB_USER: str
    DB_PASSWORD: str

    MQTT_BROKER: str
    MQTT_PORT: int = 1883
    MQTT_USERNAME: str = ""
    MQTT_PASSWORD: str = ""
    MQTT_TOPIC_TELEMETRY: str = "healthcare/+/telemetry"
    MQTT_TOPIC_ECG: str = "healthcare/+/ecg"

    # Electrode-input mV per filtered ADC count, measured for the device.
    ECG_MV_PER_COUNT: Annotated[float, Field(gt=0, allow_inf_nan=False)] | None = None

    class Config:
        env_file = ".env"


settings = Settings()
