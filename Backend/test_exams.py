"""Run python -m unittest test_exams from Backend. All recordings live in RAM."""
import unittest
from unittest.mock import patch
from fastapi import HTTPException, Response
from app.api.exams import Begin, Review, begin, finish, list_exams, review
from app.api.predictions import get_windows
from test_windows import TOPIC, payload, save_window, TestWindows as _Fixture

CODE = "esp32_01"


class ExamTests(unittest.TestCase):
    setUp = _Fixture.setUp
    tearDown = _Fixture.tearDown

    def start(self, db, name="Nguyễn An", offset=0):
        stamp = payload()["end_ms"] + offset
        with patch("app.api.exams.time_ns", return_value=stamp*1_000_000):
            return begin(CODE, Begin(patient_name=name), db)

    def live(self, db, seq=1, offset=10000):
        w = payload()
        w.update(fixture=-1, verified=None, window_id=f"11111111-{seq}", end_ms=w["end_ms"]+offset)
        return save_window(db, TOPIC, w)["data"]

    def test_exam_boundary_and_delayed_packet(self):
        with self.sessions() as db:
            first = self.start(db)
            with self.assertRaises(HTTPException):
                self.start(db, "Other")
            self.assertNotIn("exam_id", self.live(db, 1, 9999))
            self.assertNotIn("exam_id", save_window(db, TOPIC, dict(payload(),end_ms=payload()["end_ms"]+15000))["data"])
            t = payload()["end_ms"] + 20000
            with patch("app.api.exams.time_ns", return_value=t*1_000_000):
                finish(CODE, first["id"], db)
            second = self.start(db, "Other", 20000)
            self.assertEqual(self.live(db, 2, 20000)["exam_id"], first["id"])
            self.assertNotIn("exam_id", self.live(db, 3, 21000))
            self.assertEqual(self.live(db, 4, 30000)["exam_id"], second["id"])
            self.assertEqual(len(get_windows(CODE, db, first["id"])),1)
            self.assertEqual(list_exams(CODE, Response(), db)[1]["patient_name"], "Nguyễn An")
            self.assertEqual(list_exams("other", Response(), db), [])

    def test_review_is_independent_and_versioned(self):
        with self.sessions() as db:
            self.start(db)
            w = self.live(db)
            data = Review(end_ms=w["end_ms"],label="Premature",beats=[dict(sample=105,symbol="V")])
            review(CODE,w["window_id"],data,db)
            row = get_windows(CODE, db)[0]
            self.assertEqual(row["label"],"Normal")
            self.assertEqual(row["review"]["label"],"Premature")
            self.assertEqual(row["review"]["beats"][0]["sample"],105)
            self.assertEqual(row["samples_f32"],w["samples_f32"])
            for code,expected in [(CODE,409),("other",404)]:
                with self.assertRaises(HTTPException) as err:
                    review(code,w["window_id"],data,db)
                self.assertEqual(err.exception.status_code,expected)
            saved = review(CODE,w["window_id"],Review(end_ms=w["end_ms"],label=None,revision=1),db)
            self.assertEqual(saved["beats"],[])

    def test_paging(self):
        with self.sessions() as db:
            eid=self.start(db)["id"]
            for i in range(63):
                self.live(db,i,10000*(i+1))
            top=get_windows(CODE,db,eid)
            more=get_windows(CODE,db,eid,top[-1]["cursor"])
            self.assertEqual((len(top),len(more)),(60,3))
            self.assertEqual(len({w["window_id"] for w in top+more}),63)

    def test_invalid(self):
        for name in ["   ","x"*101,"a\0b"]:
            with self.assertRaises(ValueError):
                Begin(patient_name=name)
        for sample in [-1,2500]:
            with self.assertRaises(ValueError):
                Review(end_ms=payload()["end_ms"],label="Normal",beats=[dict(sample=sample,symbol="N")])


del _Fixture
