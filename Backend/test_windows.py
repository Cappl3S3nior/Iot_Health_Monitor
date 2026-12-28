"""Run from Backend with python -m unittest test_windows. No broker or project DB writes."""

import base64
import json
import struct
import unittest
from types import SimpleNamespace
from unittest.mock import patch
from sqlalchemy import BigInteger, create_engine
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.ext.compiler import compiles
from sqlalchemy.orm import sessionmaker
from app.api.predictions import get_windows
from app.models.prediction import Prediction
from app.models.device import Device
from app.models.ecg_exam import ECGExam
from app.services.window_service import save_window
from app import mqtt_client


@compiles(BigInteger, "sqlite")
def integer(*args, **kwargs):
    return "INTEGER"


@compiles(JSONB, "sqlite")
def json_type(*args, **kwargs):
    return "JSON"


TOPIC = "healthcare/esp32_01/prediction"


def payload():
    return dict(
        device_code="esp32_01",
        window_id="01234567-1",
        model="dual-v1-123456abcdef",
        end_ms=1798294100000,
        label="Normal",
        af=0.01,
        ect=0.05,
        peaks=11,
        duration_us=20000,
        fixture=0,
        verified=True,
        samples_f32=base64.b64encode(struct.pack("<2500f", *range(2500))).decode(),
    )


class TestWindows(unittest.TestCase):
    def setUp(self):
        self.engine = create_engine("sqlite://")
        # for table in [Device.__table__, Prediction.__table__]:
        for table in [Device.__table__, Prediction.__table__, ECGExam.__table__]:
            table.create(self.engine)
        self.sessions = sessionmaker(bind=self.engine)

    def tearDown(self):
        self.engine.dispose()

    def test_roundtrip(self):
        with self.sessions() as db:
            one = payload()
            event = save_window(db, TOPIC, one)
            self.assertEqual(event["data"]["start_ms"], one["end_ms"] - 10000)
            self.assertIsNone(save_window(db, TOPIC, one))
            other = dict(
                one,
                fixture=-1,
                verified=None,
                label="Premature",
                window_id="01234567-2",
                end_ms=one["end_ms"] + 10000,
            )
            save_window(db, TOPIC, other)
            rows = get_windows("esp32_01", db)
            self.assertEqual([r["source"] for r in rows], ["live", "replay"])
            self.assertEqual(rows[1], event["data"])
            self.assertEqual(get_windows("esp32_02", db), [])

    def test_live_clipping(self):
        clip = dict(adc_max=87, longest_run=8, clipped_near_r=86,
                    r_near_clip=10, radius_samples=10)
        live = dict(payload(), fixture=-1, verified=None, clipping=clip)
        with self.sessions() as db:
            event = save_window(db, TOPIC, live)
            self.assertEqual(event["data"]["clipping"], clip)
            self.assertEqual(get_windows("esp32_01", db)[0]["clipping"], clip)
            self.assertIsNone(save_window(db, TOPIC, live))
            for invalid in [
                dict(adc_max=88), dict(longest_run=9), dict(longest_run=0),
                dict(r_near_clip=12), dict(clipped_near_r=88),
                dict(adc_max=False), dict(radius_samples=11), dict(r_near_clip=0),
            ]:
                with self.subTest(invalid=invalid), self.assertRaises(ValueError):
                    save_window(db, TOPIC, dict(live, clipping=dict(clip, **invalid)))
            with self.assertRaises(ValueError):
                save_window(db, TOPIC, dict(payload(), clipping=clip))
            clean = dict(adc_max=0, longest_run=0, clipped_near_r=0,
                         r_near_clip=0, radius_samples=10)
            event = save_window(db, TOPIC, dict(live, clipping=clean, window_id="01234567-2"))
            self.assertEqual(event["data"]["clipping"], clean)

    def test_mqtt(self):
        client = unittest.mock.Mock()
        mqtt_client.on_connect(client, None, None, 0)
        client.subscribe.assert_any_call("healthcare/+/prediction", qos=1)
        with patch.object(mqtt_client, "SessionLocal", self.sessions):
            mqtt_client.on_message(
                None,
                None,
                SimpleNamespace(topic=TOPIC, payload=json.dumps(payload()).encode()),
            )
        with self.sessions() as db:
            self.assertEqual(len(get_windows("esp32_01", db)), 1)

    def test_reject_bad_frames(self):
        with self.sessions() as db:
            for overrides in [
                dict(samples_f32="short"),
                dict(samples_f32="!" * 13336),
                dict(af=float("nan")),
                dict(ect=-1),
                dict(device_code="another"),
                dict(verified=None),
                dict(fixture=-1),
                dict(label="unknown"),
                dict(peaks=1),
            ]:
                with self.assertRaises(ValueError):
                    save_window(db, TOPIC, dict(payload(), **overrides))
            self.assertEqual(db.query(Prediction).count(), 0)


if __name__ == "__main__":
    unittest.main()
