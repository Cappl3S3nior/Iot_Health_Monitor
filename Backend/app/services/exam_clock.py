"""Translate device acquisition times to the server clock for exam matching."""
from collections import deque
from dataclasses import dataclass


@dataclass(frozen=True)
class Alignment:
    offset_ms: int
    margin_ms: int


class ExamClock:
    """Only the MQTT consumer accesses this state. No patient or signal data."""

    def __init__(self):
        self.devices = {}

    def reset(self):
        self.devices.clear()

    def observe(self, device, boot, stamp_ms, received_ms):
        if boot is None:
            return None
        if device not in self.devices or self.devices[device][0] != boot:
            self.devices[device] = (boot, deque(maxlen=400))
        points = self.devices[device][1]
        if points:
            stamp, arrival = points[-1]
            if stamp_ms == stamp:
                return None
            # # Restart calibration after a clock step, reconnect or long pause.
            # if (stamp_ms < stamp or received_ms < arrival or
                    # stamp_ms - stamp > 3000 or received_ms - arrival > 3000):
            # Keep earlier observations across pauses for delayed windows.
            # Discard the old time base if either clock jumps backwards.
            if stamp_ms < stamp or received_ms < arrival:
                points.clear()
        points.append((stamp_ms, received_ms))
        # This short estimate is only for the dashboard's clock indicator.
        if len(points) < 10:
            return None
        recent = list(points)[-10:]
        if stamp_ms - recent[0][0] > 3500:
            return None
        return min(arrival - stamp for stamp, arrival in recent)

    def align(self, device, window_id, start_ms, end_ms, received_ms):
        boot, points = self.devices.get(device, (None, ()))
        if boot != int(window_id.split("-")[0], 16):
            return None
        # Use only packets near this window, including for delayed predictions.
        # Estimate each part separately to detect a step in either clock.
        groups = [[], [], [], []]
        previous = start_ms
        for stamp, arrival in points:
            if start_ms <= stamp < end_ms:
                if stamp - previous > 3000:
                    return None
                previous = stamp
                groups[(stamp - start_ms) // 2500].append(arrival - stamp)
        if any(len(part) < 3 for part in groups):
            return None
        # A burst of old queued packets cannot establish a 10-second time base.
        # Low-delay observations reduce bias from Wi-Fi and MQTT queues.
        floors = [min(part) for part in groups]
        spread = max(floors) - min(floors)
        if spread > 500:
            return None
        offset = min(floors)
        margin = 250 + spread
        if end_ms + offset > received_ms or received_ms - end_ms - offset > 60000:
            return None
        return Alignment(offset, margin)


exam_clock = ExamClock()
