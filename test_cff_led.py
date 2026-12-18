"""Tests du calcul d'état, sans réseau ni GPIO : python3 -m unittest -v"""

import unittest
from datetime import datetime, timedelta, timezone

from cff_led import DEFAULTS, compute_state

TZ = timezone(timedelta(hours=1))
NOW = datetime(2026, 12, 18, 7, 0, tzinfo=TZ)
CFG = dict(DEFAULTS)  # fenêtre 36 min, seuils 3 / 10


def connection(minutes_from_now, delay=0, prognosis_offset=None):
    """Une correspondance factice au format de l'API."""
    scheduled = NOW + timedelta(minutes=minutes_from_now)
    stop = {"departure": scheduled.strftime("%Y-%m-%dT%H:%M:%S%z"), "delay": delay}
    if prognosis_offset is not None:
        prognosis = scheduled + timedelta(minutes=prognosis_offset)
        stop["prognosis"] = {"departure": prognosis.strftime("%Y-%m-%dT%H:%M:%S%z")}
    return {"from": stop}


class ComputeStateTest(unittest.TestCase):
    def state(self, *connections):
        return compute_state(list(connections), NOW, CFG)[0]

    def test_on_time(self):
        self.assertEqual(self.state(connection(5), connection(20)), "ok")

    def test_minor_delay(self):
        self.assertEqual(self.state(connection(5), connection(20, delay=5)), "minor")

    def test_major_delay(self):
        self.assertEqual(self.state(connection(5, delay=5), connection(20, delay=15)), "major")

    def test_thresholds_are_inclusive(self):
        self.assertEqual(self.state(connection(5, delay=2)), "ok")
        self.assertEqual(self.state(connection(5, delay=3)), "minor")
        self.assertEqual(self.state(connection(5, delay=10)), "major")

    def test_no_train_is_ok(self):
        self.assertEqual(self.state(), "ok")

    def test_train_beyond_window_is_ignored(self):
        self.assertEqual(self.state(connection(40, delay=20)), "ok")

    def test_late_train_scheduled_in_the_past_counts(self):
        # Prévu il y a 5 min, 8 min de retard : il n'est pas encore parti.
        self.assertEqual(self.state(connection(-5, delay=8)), "minor")

    def test_departed_train_is_ignored(self):
        # Prévu il y a 10 min, 3 min de retard : déjà parti.
        self.assertEqual(self.state(connection(-10, delay=3)), "ok")

    def test_null_delay_uses_prognosis(self):
        self.assertEqual(self.state(connection(5, delay=None, prognosis_offset=12)), "major")

    def test_null_delay_without_prognosis_is_ok(self):
        self.assertEqual(self.state(connection(5, delay=None)), "ok")

    def test_trains_are_listed_once(self):
        _, trains = compute_state([connection(5), connection(5, delay=4)], NOW, CFG)
        self.assertEqual(trains, [(NOW + timedelta(minutes=5), 4)])


if __name__ == "__main__":
    unittest.main()
