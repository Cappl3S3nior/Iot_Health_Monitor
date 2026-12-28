"""Regression checks for MAX30100 timeouts and the telemetry sent to the dashboard."""
import json
from pathlib import Path
from types import SimpleNamespace
import subprocess
import tempfile
import unittest
from unittest.mock import MagicMock, patch

from app import mqtt_client

WATCH_TEST = r"""
#include "PulseWatch.h"
#include <assert.h>
int main(void) {
    PulseWatch p={0};
    assert(pulse_poll(&p,0)==PULSE_UNAVAILABLE);
    pulse_sample(&p,1,false,false);
    assert(p.state==PULSE_NO_CONTACT);
    pulse_sample(&p,10,true,false);
    assert(p.state==PULSE_ACQUIRING);
    for (unsigned i=20;i<=5010;i+=10) pulse_sample(&p,i,true,false);
    assert(p.state==PULSE_LOST);
    pulse_sample(&p,5030,true,true);
    for (unsigned i=5040;i<7530;i+=10) pulse_sample(&p,i,true,false);
    assert(p.state==PULSE_VALID);
    assert(pulse_poll(&p,7530)==PULSE_LOST);
    pulse_sample(&p,7540,true,true);
    assert(p.state==PULSE_VALID);
    pulse_sample(&p,7550,false,false);
    assert(p.state==PULSE_NO_CONTACT);
    pulse_sample(&p,7560,true,true);
    assert(pulse_poll(&p,8059)==PULSE_VALID);
    assert(pulse_poll(&p,8060)==PULSE_UNAVAILABLE);
    pulse_sample(&p,UINT32_MAX-40,true,true);
    assert(pulse_poll(&p,80)==PULSE_VALID);
    assert(!pulse_due(149,0,PULSE_NO_CONTACT,PULSE_VALID));
    assert(pulse_due(150,0,PULSE_NO_CONTACT,PULSE_VALID));
    assert(!pulse_due(999,0,PULSE_VALID,PULSE_VALID));
    assert(pulse_due(1000,0,PULSE_VALID,PULSE_VALID));
    return 0;
}
"""


class PulseTests(unittest.TestCase):
    def test_watch(self):
        fw = Path(__file__).resolve().parents[1] / "Firmware_ESP32"
        with tempfile.TemporaryDirectory() as tmp:
            program = Path(tmp) / "watch.exe"
            subprocess.run(["gcc", "-std=c11", "-Wall", "-Werror", "-I", str(fw),
                            str(fw / "PulseWatch.c"), "-x", "c", "-", "-o", str(program)],
                           input=WATCH_TEST, text=True, check=True)
            subprocess.run([str(program)], check=True)

    def test_telemetry(self):
        db = MagicMock()
        with (patch.object(mqtt_client, "SessionLocal", return_value=db),
              patch.object(mqtt_client, "get_or_create_device"),
              patch.object(mqtt_client, "check_and_create_alerts"),
              patch.object(mqtt_client, "save_telemetry") as save,
              patch.object(mqtt_client, "loop_ref", object()),
              patch.object(mqtt_client.asyncio, "run_coroutine_threadsafe"),
              patch.object(mqtt_client.manager, "broadcast_json", new=MagicMock()) as broadcast):
            for state, hr in [("valid", 76.75), ("lost", None), ("unavailable", None),
                              ("no_contact", 0), ("acquiring", None), (None, 72)]:
                save.return_value = SimpleNamespace(ts="2026-12-28T12:00:00+07:00", heart_rate=hr,
                    spo2=None, systolic_bp=None, diastolic_bp=None, body_temp=None,
                    ecg_value=None, signal_quality=None, battery_level=None)
                data = dict(device_code="test",timestamp=save.return_value.ts,heart_rate=hr)
                if state:
                    data["pulse_state"] = state
                packet = SimpleNamespace(topic="healthcare/test/telemetry",payload=json.dumps(data).encode())
                broadcast.reset_mock()
                mqtt_client.on_message(None,None,packet)
                broadcast.assert_called_once()
                event = broadcast.call_args.args[0]["data"]
                self.assertEqual(event["pulse_state"],state)
                self.assertEqual(event["heart_rate"],hr)
                self.assertGreater(event["received_ms"],0)
