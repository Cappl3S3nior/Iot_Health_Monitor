"""A name belongs to one time interval, not to every recording of a device."""
from sqlalchemy import BigInteger, Column, ForeignKey, Index, Integer, String
from app.db import Base


class ECGExam(Base):
    __tablename__ = "ecg_exams"

    id = Column(Integer, primary_key=True)
    device_id = Column(Integer, ForeignKey("devices.id", ondelete="CASCADE"), nullable=False)
    patient_name = Column(String(100), nullable=False)
    started_ms = Column(BigInteger, nullable=False)
    ended_ms = Column(BigInteger)

    __table_args__ = (
        Index("ix_ecg_exam_device_start", device_id, started_ms),
        Index("uq_ecg_exam_active", device_id, unique=True,
              postgresql_where=ended_ms.is_(None), sqlite_where=ended_ms.is_(None)),
    )

    def public(self):
        return dict(id=self.id, patient_name=self.patient_name,
                    started_ms=self.started_ms, ended_ms=self.ended_ms)
