"""Run python -m unittest test_exam_clock from Backend. All writes use SQLite RAM."""
import unittest
from unittest.mock import patch

from fastapi import Response

from app.api.exams import Begin, Review, begin, finish, list_exams, review
from app.api.predictions import get_windows
from app.services.exam_clock import exam_clock
# from test_windows import TOPIC, TestWindows as _Fixture, payload, save_window
import test_windows
from test_windows import TOPIC, payload, save_window

DEVICE = "esp32_01"
BOOT = 0x11111111
T = payload()["end_ms"]
SKEW = 212417


class AlignmentTests(unittest.TestCase):
    def setUp(self):
        # _Fixture.setUp(self)
        test_windows.TestWindows.setUp(self)
        exam_clock.reset()
        self.db = self.sessions()
        self.one = self.start(0)

    def tearDown(self):
        self.db.close()
        exam_clock.reset()
        # _Fixture.tearDown(self)
        test_windows.TestWindows.tearDown(self)

    def start(self, ms):
        with patch("app.api.exams.time_ns", return_value=(T+ms)*1000000):
            return begin(DEVICE, Begin(patient_name="Test "+str(ms)), self.db)

    def samples(self, start, skew=SKEW, boot=BOOT, step=0):
        for i in range(50):
            actual = T + start + 200*i
            # A few late packets must not shift the whole window.
            arrival = actual + (120 if i % 9 == 0 else 0)
            if i >= 25:
                arrival += step
            exam_clock.observe(DEVICE, boot, actual-skew, arrival)

    def live(self, start, seq, skew=SKEW, delay=1500):
        data = dict(payload(), window_id=f"{BOOT:08x}-{seq}", fixture=-1,
                    verified=None, end_ms=T+start+10000-skew)
        return save_window(self.db, TOPIC, data, received_ms=T+start+10000+delay)

    def test_slow_device_delayed_prediction_two_people(self):
        self.samples(2000)
        self.samples(15000)
        self.samples(28000)
        with patch("app.api.exams.time_ns", return_value=(T+20000)*1000000):
            finish(DEVICE, self.one["id"], self.db)
        two = self.start(20000)
        first = self.live(2000, 1, delay=29000)["data"]
        self.assertEqual(first["exam_id"], self.one["id"])
        self.assertEqual(first["end_ms"], T+12000-SKEW)
        self.assertEqual(first["aligned_start_ms"], T+2000)
        self.assertIsNone(self.live(2000, 1))
        self.assertNotIn("exam_id", self.live(15000, 2)["data"])
        self.assertEqual(self.live(28000, 3)["data"]["exam_id"], two["id"])
        self.assertEqual(len(get_windows(DEVICE, self.db, two["id"])), 1)
        counts = list_exams(DEVICE, Response(), self.db)
        self.assertEqual([(e["window_count"], e["legacy_count"]) for e in counts], [(1, 0), (1, 0)])
        review(DEVICE, first["window_id"], Review(end_ms=first["end_ms"], revision=0,
                                                 label="Uncertain"), self.db)
        row = get_windows(DEVICE, self.db, self.one["id"])[0]
        self.assertEqual(row["review"]["revision"], 1)
        self.assertEqual(row["aligned_end_ms"], T+12000)

    def test_no_evidence_no_assignment_even_when_raw_clock_matches(self):
        self.assertEqual(self.live(2000, 1, skew=0)["data"]["clock_state"], "unverified")
        self.samples(2000, skew=0, boot=44)
        self.assertNotIn("exam_id", self.live(2000, 2, skew=0)["data"])
        self.samples(12000, skew=0, step=1500)
        self.assertNotIn("exam_id", self.live(12000, 3, skew=0)["data"])
        self.assertEqual(len(get_windows(DEVICE, self.db)), 3)
        self.assertEqual(get_windows(DEVICE, self.db, self.one["id"]), [])

    def test_fast_clock_margin_and_replay(self):
        self.samples(100, skew=-21200)
        self.assertNotIn("exam_id", self.live(100, 1, skew=-21200)["data"])
        self.samples(10100, skew=-21200)
        w = self.live(10100, 2, skew=-21200)["data"]
        self.assertEqual(w["clock_offset_ms"], -21200)
        self.assertEqual(w["window_count"], 1)
        self.assertEqual(w["exam_id"], self.one["id"])
        replay = save_window(self.db, TOPIC, payload(), received_ms=T+20000)["data"]
        self.assertNotIn("exam_id", replay)
        self.assertNotIn("aligned_start_ms", replay)

    def test_legacy_and_new_counts_across_pages(self):
        for i in range(61):
            data = dict(payload(), window_id=f"01234567-{i}", end_ms=T+10000*(i+1),
                        fixture=-1, verified=None)
            save_window(self.db, TOPIC, data)
        result = list_exams(DEVICE, Response(), self.db)[0]
        self.assertEqual(result["window_count"], 61)
        self.assertEqual(result["legacy_count"], 61)
        self.assertEqual(len(get_windows(DEVICE, self.db, self.one["id"])), 60)


# del _Fixture
