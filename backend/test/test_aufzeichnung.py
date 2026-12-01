# -*- test-case-name: backend.test.test_aufzeichnung -*-
"""Verdichtete Aufzeichnung (Block `aufzeichnung:` einer Routine, 01.12.2026): ein Wert je Takt, Texte nur bei Aenderung,
GC-Werte einzeln, normierte GC-Werte gar nicht; ohne Einstellung wie bisher jeder Messwert."""
from collections import defaultdict

from twisted.trial import unittest

from backend.experiments.aufzeichnung import Aufzeichnung, einstellungen

CONFIG = {"takt_s": 5, "mittelwert": True, "nur_bei_messung": ["microgc.gc_*"], "ohne": ["microgc.gc_*_norm"]}


def _neu(config):
    ziel = {name: defaultdict(list) for name in ("psu1", "liquiline", "microgc", "pumpe")}
    return ziel, Aufzeichnung(ziel, config)


class AufzeichnungTests(unittest.TestCase):
    def test_ohne_einstellung_jeder_wert(self):
        for config in (None, {}, {"takt_s": 0}):
            ziel, aufz = _neu(config)
            for i in range(10):
                aufz.eintragen("psu1", "current", 0.5, 100.0 + i * 0.5)
                aufz.eintragen("liquiline", "ph_unit", "pH", 100.0 + i)
            aufz.abschliessen()
            self.assertFalse(aufz.aktiv)
            self.assertEqual(len(ziel["psu1"]["current"]), 10)
            self.assertEqual(len(ziel["liquiline"]["ph_unit"]), 10)

    def test_mittelwert_je_takt_mit_erstem_und_letztem_wert(self):
        ziel, aufz = _neu(CONFIG)
        for i in range(21):                       # 0..10 s alle 0,5 s, Wert = Zeit (linear)
            aufz.eintragen("psu1", "charge", float(i) / 2, 100.0 + i / 2)
        aufz.abschliessen()
        reihe = ziel["psu1"]["charge"]
        self.assertEqual(reihe[0], (100.0, 0.0))            # erster Messwert unveraendert
        self.assertEqual(reihe[-1], (110.0, 10.0))          # Endstand unveraendert
        self.assertEqual(len(reihe), 4)                     # Start, Takt 0, Takt 1, Ende
        for zeit, wert in reihe:                            # Mittel liegt auf der Geraden
            self.assertAlmostEqual(wert, zeit - 100.0)
        self.assertEqual([z for z, _ in reihe], sorted(z for z, _ in reihe))

    def test_letzter_wert_statt_mittelwert(self):
        ziel, aufz = _neu({"takt_s": 5, "mittelwert": False})
        for i in range(21):
            aufz.eintragen("psu1", "charge", float(i), 100.0 + i / 2)
        aufz.abschliessen()
        self.assertEqual(ziel["psu1"]["charge"], [(100.0, 0.0), (104.5, 9.0), (109.5, 19.0), (110.0, 20.0)])

    def test_gleiche_werte_bleiben_unveraendert_ganzzahlig(self):
        ziel, aufz = _neu(CONFIG)
        for i in range(12):
            aufz.eintragen("pumpe", "speed_rpm", 113, 100.0 + i)
        aufz.abschliessen()
        self.assertTrue(all(wert == 113 and isinstance(wert, int) for _, wert in ziel["pumpe"]["speed_rpm"]))

    def test_texte_und_bool_nur_bei_aenderung(self):
        ziel, aufz = _neu(CONFIG)
        for i in range(100):
            aufz.eintragen("liquiline", "ph_unit", "pH", 100.0 + i)
            aufz.eintragen("liquiline", "ph_status", "Bad" if 40 <= i < 50 else "Good", 100.0 + i)
            aufz.eintragen("pumpe", "running", i < 90, 100.0 + i)
        aufz.abschliessen()
        self.assertEqual(ziel["liquiline"]["ph_unit"], [(100.0, "pH")])
        self.assertEqual(ziel["liquiline"]["ph_status"], [(100.0, "Good"), (140.0, "Bad"), (150.0, "Good")])
        self.assertEqual(ziel["pumpe"]["running"], [(100.0, True), (190.0, False)])

    def test_gc_einzeln_und_norm_gar_nicht(self):
        ziel, aufz = _neu(CONFIG)
        for i, zeit in enumerate((100.0, 550.0, 1000.0)):
            aufz.eintragen("microgc", "gc_H2", 1.0 + i, zeit)
            aufz.eintragen("microgc", "gc_H2_norm", 1.1 + i, zeit)
            aufz.eintragen("microgc", "gc_run_name", f"V_{i}", zeit)
        aufz.abschliessen()
        self.assertEqual(ziel["microgc"]["gc_H2"], [(100.0, 1.0), (550.0, 2.0), (1000.0, 3.0)])
        self.assertNotIn("gc_H2_norm", ziel["microgc"])
        self.assertEqual(len(ziel["microgc"]["gc_run_name"]), 3)

    def test_state_immer_vollstaendig(self):
        ziel, aufz = _neu(CONFIG)
        for i, zustand in enumerate(("Ready", "Busy", "Busy", "Ready")):
            aufz.eintragen("psu1", "state", zustand, 100.0 + i)
        self.assertEqual(len(ziel["psu1"]["state"]), 4)

    def test_abschliessen_mehrfach(self):
        ziel, aufz = _neu(CONFIG)
        for i in range(8):
            aufz.eintragen("psu1", "current", 0.1 * i, 100.0 + i)
        aufz.abschliessen()
        einmal = list(ziel["psu1"]["current"])
        aufz.abschliessen()
        self.assertEqual(ziel["psu1"]["current"], einmal)

    def test_einstellungen_fehlertolerant(self):
        self.assertEqual(einstellungen({"takt_s": "abc"})["takt_s"], 0.0)
        self.assertEqual(einstellungen(None)["takt_s"], 0.0)
        self.assertEqual(einstellungen(CONFIG)["ohne"], ["microgc.gc_*_norm"])


class LaufEinstellungenTests(unittest.TestCase):
    def test_log_level_und_zwischenspeichern(self):
        e = einstellungen({"takt_s": 5, "log_level": "WARN", "zwischenspeichern_min": 5})
        self.assertEqual((e["log_level"], e["zwischenspeichern_min"]), ("warn", 5.0))
        e = einstellungen({"log_level": "laut", "zwischenspeichern_min": "x"})
        self.assertEqual((e["log_level"], e["zwischenspeichern_min"]), (None, 0.0))
        e = einstellungen(None)
        self.assertEqual((e["log_level"], e["zwischenspeichern_min"]), (None, 0.0))
