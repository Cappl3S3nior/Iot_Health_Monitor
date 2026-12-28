import asyncio
from time import time_ns
import json
import traceback

import paho.mqtt.client as mqtt

from app.config import settings
from app.db import SessionLocal
from app.schemas.reading import ECGPayload, TelemetryPayload
from app.services.alert_service import check_and_create_alerts
from app.services.device_service import get_or_create_device
from app.services.ecg_service import save_ecg_packet
from app.services.window_service import save_window
from app.services.exam_clock import exam_clock
from app.services.ecg_units import ecg_sample_fields, ecg_value_fields
from app.services.reading_service import save_telemetry
from app.websocket_manager import manager

loop_ref = None


def set_event_loop(loop):
    global loop_ref
    loop_ref = loop


def on_connect(client, userdata, flags, rc):
    exam_clock.reset()
    print("Connected to MQTT broker with result code:", rc)
    client.subscribe(settings.MQTT_TOPIC_TELEMETRY)
    client.subscribe(settings.MQTT_TOPIC_ECG)
    client.subscribe("healthcare/+/prediction", qos=1)


def on_message(client, userdata, msg):
    received_ms = time_ns() // 1_000_000
    topic = msg.topic
    # payload_str = msg.payload.decode("utf-8")
    # print("MQTT message received:", topic, payload_str)
    if topic.endswith("/prediction") and len(msg.payload) > 16000:
        return

    try:
        payload_str = msg.payload.decode("utf-8")
        data = json.loads(payload_str)
    except Exception as e:
        print("Invalid JSON:", e)
        return

    db = SessionLocal()
    try:
        if topic.endswith("/prediction"):
            # event = save_window(db, topic, data)
            event = save_window(db, topic, data, received_ms=received_ms)
            if event and loop_ref:
                asyncio.run_coroutine_threadsafe(manager.broadcast_json(event), loop_ref)
            return
        if topic.endswith("/telemetry"):
            payload = TelemetryPayload(**data)
            device = get_or_create_device(db, payload.device_code)
            row = save_telemetry(db, device.id, payload)
            alerts = check_and_create_alerts(db, device.id, payload)

            # print("[MQTT] telemetry received:", payload.device_code)
            ws_data = {
                "type": "telemetry",
                "device_code": payload.device_code,
                "data": {
                    "timestamp": str(row.ts),
                    "received_ms": received_ms,
                    "pulse_state": payload.pulse_state,
                    "heart_rate": row.heart_rate,
                    "spo2": row.spo2,
                    "systolic_bp": row.systolic_bp,
                    "diastolic_bp": row.diastolic_bp,
                    "body_temp": row.body_temp,
                    **ecg_value_fields(row.ecg_value),
                    "signal_quality": row.signal_quality,
                    "battery_level": row.battery_level,
                },
            }

            if payload.ai_status is not None:
                ws_data["data"]["ai_status"] = payload.ai_status.model_dump()

            if loop_ref:
                # print("[MQTT] broadcasting telemetry...")
                asyncio.run_coroutine_threadsafe(
                    manager.broadcast_json(ws_data), loop_ref
                )

        elif topic.endswith("/ecg"):
            payload = ECGPayload(**data)
            if topic != f"healthcare/{payload.device_code}/ecg":
                raise ValueError("Device and topic differ")
            offset = None
            if (payload.sampling_rate == 250 and payload.samples and
                    payload.timestamp.tzinfo is not None and not getattr(msg, "retain", False)):
                offset = exam_clock.observe(payload.device_code, payload.boot_id,
                                            round(payload.timestamp.timestamp() * 1000), received_ms)
            device = get_or_create_device(db, payload.device_code)
            row = save_ecg_packet(db, device.id, payload)

            # print("[MQTT] ecg received:", payload.device_code)
            ws_data = {
                "type": "ecg",
                "device_code": payload.device_code,
                "data": {
                    "timestamp": str(row.ts),
                    "received_ms": received_ms,
                    "sampling_rate": row.sampling_rate,
                    **ecg_sample_fields(row.samples),
                    "boot_id": payload.boot_id,
                    "first_sample": payload.first_sample,
                    "exam_offset_ms": offset,
                },
            }
            if loop_ref:
                # print("[MQTT] broadcasting ecg...")
                asyncio.run_coroutine_threadsafe(
                    manager.broadcast_json(ws_data), loop_ref
                )

    except Exception as e:
        # print("MQTT processing error:", e)
        # traceback.print_exc()
        db.rollback()
        print("MQTT processing error:", topic, type(e).__name__)
        if not topic.endswith("/prediction"):
            traceback.print_exc()
    finally:
        db.close()


def start_mqtt():
    client = mqtt.Client()
    if settings.MQTT_USERNAME:
        client.username_pw_set(settings.MQTT_USERNAME, settings.MQTT_PASSWORD)

    client.on_connect = on_connect
    client.on_message = on_message
    client.connect(settings.MQTT_BROKER, settings.MQTT_PORT, 60)
    client.loop_start()
    return client
