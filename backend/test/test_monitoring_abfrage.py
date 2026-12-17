# -*- test-case-name: backend.test.test_monitoring_abfrage -*-
"""Monitoring-Abfrage bei langen Laeufen (01.12.2026): get_updates per Binaersuche liefert dasselbe wie der
alte Durchlauf, und remote_get_updates gibt beim Oeffnen der Seite nur den laufenden Versuch, ausgeduennt."""
import random
import time

from twisted.trial import unittest

from backend.helpers_exceptions import BaseObservable, ausduennen
from backend.setup.setup import Setup


class Quelle(BaseObservable):
    def __init__(self):
        super().__init__()


def _alt(reihe, from_timestamp=None, to_timestamp=None):
    from_timestamp = from_timestamp or 0
    to_timestamp = to_timestamp or time.time()
    return [p for p in reihe if from_timestamp < p[0] <= to_timestamp]


class GetUpdatesTests(unittest.TestCase):
    def setUp(self):
        self.quelle = Quelle()
        zufall = random.Random(1)
        t = 1000.0
        for i in range(5000):
            t += zufall.choice((0.0, 0.5, 0.5, 1.0))        # auch gleiche Zeitstempel
            self.quelle.update_observables({"wert": zufall.choice((i * 0.1, "Text", True))}, t)
        self.reihe = self.quelle.observables["wert"]

    def test_wie_der_alte_durchlauf(self):
        zufall = random.Random(2)
        t0, t1 = self.reihe[0][0], self.reihe[-1][0]
        grenzen = [(None, None), (None, t0), (t0, None), (t1, None), (t1 - 0.5, t1), (0, 1), (t0 - 5, t0)]
        grenzen += [tuple(sorted((zufall.uniform(t0 - 10, t1 + 10), zufall.uniform(t0 - 10, t1 + 10)))) for _ in range(300)]
        grenzen += [(p[0], q[0]) for p, q in zip(self.reihe[::97], self.reihe[50::97])]   # genau auf Zeitstempeln
        for von, bis in grenzen:
            self.assertEqual(self.quelle.get_updates("wert", von, bis), _alt(self.reihe, von, bis), (von, bis))

    def test_unbekannte_observable_leer(self):
        self.assertEqual(self.quelle.get_updates("gibt_es_nicht"), [])

    def test_ausduennen(self):
        self.assertIs(ausduennen(self.reihe, 6000), self.reihe)                 # kurz genug: unveraendert
        duenn = ausduennen(self.reihe, 2000)
        self.assertLessEqual(len(duenn), 2001)
        self.assertEqual((duenn[0], duenn[-1]), (self.reihe[0], self.reihe[-1]))
        self.assertEqual(duenn, sorted(duenn, key=lambda p: p[0]))
        self.assertEqual(ausduennen([], 10), [])


class FakeExperiment:
    id = "lauf"
    parameters = {}
    observable_details = [["geraet", "wert", "float", ""], ["geraet", "gc", "float", ""]]

    def __init__(self, start):
        self.starting_time = start


class FakeSetup:
    MAX_UPDATES_PER_OBSERVABLE = Setup.MAX_UPDATES_PER_OBSERVABLE
    _planned_duration_s = Setup._planned_duration_s
    _TIME_UNITS_S = Setup._TIME_UNITS_S
    _teilschritt = Setup._teilschritt                    # 17.12.2026: Teilschritt einer Kette (hier: keiner)
    _laufender_schritt = staticmethod(Setup._laufender_schritt)
    _schritt_dauer_s = Setup._schritt_dauer_s

    def __init__(self, geraet, experiment):
        self.devices_and_channels = {"geraet": geraet}
        self.current_experiment = experiment


class RemoteGetUpdatesTests(unittest.TestCase):
    def setUp(self):
        self.geraet = Quelle()
        jetzt = time.time()
        self.start = jetzt - 20000.0
        for i in range(30000):                                   # 10000 s frueherer Lauf + 20000 s laufender
            self.geraet.update_observables({"wert": float(i)}, jetzt - 30000.0 + i)
        for i in range(5):
            self.geraet.update_observables({"gc": float(i)}, self.start + 100 + i * 450)
        self.setup = FakeSetup(self.geraet, FakeExperiment(self.start))

    def test_seite_oeffnen_nur_laufender_versuch_und_ausgeduennt(self):
        antwort = Setup.remote_get_updates(self.setup)
        werte = antwort["updates"]["geraet"]["wert"]
        self.assertLessEqual(len(werte), Setup.MAX_UPDATES_PER_OBSERVABLE + 1)
        self.assertGreaterEqual(werte[0][0], self.start - 1.0)                 # nichts vom frueheren Lauf
        self.assertEqual(werte[-1], self.geraet.observables["wert"][-1])       # aktueller Wert dabei
        self.assertEqual(len(antwort["updates"]["geraet"]["gc"]), 5)           # GC-Messungen vollstaendig

    def test_laufende_abfrage_unveraendert(self):
        letzter = self.geraet.observables["wert"][-1][0]
        antwort = Setup.remote_get_updates(self.setup, from_timestamp=str(letzter - 3.0))
        self.assertEqual(antwort["updates"]["geraet"]["wert"], self.geraet.observables["wert"][-3:])
