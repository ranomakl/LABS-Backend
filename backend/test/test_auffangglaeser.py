# -*- test-case-name: backend.test.test_auffangglaeser -*-
"""Zwei Auffangglaeser am Ventil hinter der Low-Flow-Pumpe und Schalter "Dauerbetrieb" (Messstand II, 21.12.2026).
Vorgabe: Versuche laufen hintereinander, das Post-Handling entleert abwechselnd in Glas A und B; ein benutztes
Glas muss im Frontend als getauscht bestaetigt werden, sonst wartet das Post-Handling vor dem ersten Schritt.
Lauf: python -m twisted.trial backend.test.test_auffangglaeser"""
import json
import tempfile
from pathlib import Path

import yaml
from twisted.logger import Logger
from twisted.trial import unittest

from backend.drivers.auffangglaeser import Auffangglaeser
from backend.drivers.raspi_gpio_relay_valve import Device
from backend.setup import setup as setup_modul
from backend.setup.setupstates import Paused, Ready, Busy

ROOT = Path(__file__).resolve().parents[2]


class AuffangglaeserTests(unittest.TestCase):
    def setUp(self):
        self.datei = Path(tempfile.mkdtemp()) / "glaeser.json"

    def test_anfang_beide_frisch_a_ist_dran(self):
        g = Auffangglaeser(self.datei)
        self.assertEqual((g.zustand, g.naechstes), ({"A": "frisch", "B": "frisch"}, "A"))

    def test_abwechselnd_und_voll(self):
        g = Auffangglaeser(self.datei)
        g.benutzen("A")
        self.assertEqual((g.zustand["A"], g.naechstes), ("voll", "B"))
        g.benutzen("B")
        self.assertEqual((g.zustand, g.naechstes), ({"A": "voll", "B": "voll"}, "A"))
        self.assertFalse(g.ist_frisch("A"))
        g.getauscht("A")
        self.assertTrue(g.ist_frisch("A"))
        self.assertEqual(g.naechstes, "A")              # der Tausch aendert nicht, welches Glas dran ist

    def test_stand_uebersteht_den_neustart(self):
        g = Auffangglaeser(self.datei)
        g.benutzen("A")
        neu = Auffangglaeser(self.datei)
        self.assertEqual((neu.zustand, neu.naechstes), ({"A": "voll", "B": "frisch"}, "B"))
        self.assertEqual(json.loads(self.datei.read_text()), {"A": "voll", "B": "frisch", "naechstes": "B"})

    def test_kaputte_datei_ist_wie_keine(self):
        self.datei.write_text("{kaputt")
        g = Auffangglaeser(self.datei)
        self.assertEqual((g.zustand, g.naechstes), ({"A": "frisch", "B": "frisch"}, "A"))


class Ventil(Device):
    """Treiber ohne Pin und ohne Befehlsschlange: zeichnet auf, was er getan haette."""

    def __init__(self, datei):       # noqa - bewusst ohne super().__init__ (kein GPIO, kein Reactor)
        self.pin_number = 22
        self.safe_state = "A"
        self.log = Logger(namespace="test")
        self.glaeser = Auffangglaeser(datei)
        self.glas_aktiv = self.glas_wartet = None
        self.gestellt, self.sofort, self.gemeldet, self.wartet_auf = [], [], [], []

    def set_position(self, position, **kwargs):
        self.gestellt.append(position)
        return "cmd"

    def drive_pin(self, commandstring):
        self.sofort.append(commandstring)

    def update_observables(self, observables, timestamp=None):
        self.assertion_zeit = timestamp
        self.gemeldet.append(observables)

    def busy(self, condition, *args, **kwargs):
        self.wartet_auf.append(condition)
        return "wartet"


class VentilTests(unittest.TestCase):
    def setUp(self):
        self.v = Ventil(Path(tempfile.mkdtemp()) / "glaeser.json")

    def _versuch_ende(self):
        Device.final_commands(self.v)

    def test_zwei_versuche_ohne_eingriff(self):
        self.assertEqual(self.v.naechstes_glas(), "cmd")
        self.assertEqual((self.v.gestellt, self.v.glas_aktiv), (["A"], "A"))
        self._versuch_ende()
        self.assertIsNone(self.v.glas_aktiv)
        self.v.naechstes_glas()
        self.assertEqual(self.v.gestellt, ["A", "A", "B"])          # dazwischen: Routinenende -> safe_state A
        self.assertEqual(self.v.wartet_auf, [])
        self.assertEqual(self.v.glaeser_zustand(), {"A": "voll", "B": "voll", "naechstes": "A", "aktiv": "B", "wartet": None})

    def test_dritter_versuch_wartet_bis_zur_bestaetigung(self):
        for _ in range(2):
            self.v.naechstes_glas()
            self._versuch_ende()
        self.v.gestellt.clear()
        self.assertEqual(self.v.naechstes_glas(), "wartet")
        self.assertEqual(self.v.gestellt, [])                         # nichts gestellt, nichts gepumpt
        self.assertEqual(self.v.glas_wartet, "A")
        bedingung = self.v.wartet_auf[0]
        self.assertEqual((bedingung.observable_name, bedingung.value), ("glas", "A"))
        self.assertEqual(self.v.gemeldet[-1], {"glas": "wartet auf A"})
        # das falsche Glas bestaetigen loest die Wartestellung nicht
        self.v.glas_getauscht("B")
        self.assertEqual((self.v.glas_wartet, self.v.sofort), ("A", []))
        # das richtige: Ventil sofort auf A, Bedingung erfuellt, A wieder voll, B ist dran (und frisch)
        stand = self.v.glas_getauscht("a")
        self.assertEqual(self.v.sofort, ["SET_A"])
        self.assertEqual(self.v.gemeldet[-1], {"glas": "A"})
        self.assertIsNotNone(self.v.assertion_zeit)                   # Zeitstempel ausdruecklich gesetzt
        self.assertEqual(stand, {"A": "voll", "B": "frisch", "naechstes": "B", "aktiv": "A", "wartet": None})

    def test_tausch_waehrend_des_versuchs_aendert_das_laufende_glas_nicht(self):
        self.v.naechstes_glas()                       # Versuch 1 -> A
        self._versuch_ende()
        self.v.naechstes_glas()                       # Versuch 2 -> B, laeuft
        self.v.glas_getauscht("A")                    # A getauscht, waehrend B befuellt wird
        self.assertEqual((self.v.glas_aktiv, self.v.sofort), ("B", []))
        self._versuch_ende()
        self.v.gestellt.clear()
        self.assertEqual(self.v.naechstes_glas(), "cmd")              # Versuch 3 -> A ohne Warten
        self.assertEqual(self.v.gestellt, ["A"])

    def test_glas_das_gerade_befuellt_wird_laesst_sich_nicht_bestaetigen(self):
        self.v.naechstes_glas()
        self.assertRaises(ValueError, self.v.glas_getauscht, "A")
        self.assertEqual(self.v.glaeser.zustand["A"], "voll")

    def test_abbruch_vor_dem_posthandling_laesst_das_glas_frisch(self):
        self._versuch_ende()                          # Versuch bricht ab, bevor post_glas dran war
        self.assertEqual(self.v.glaeser_zustand()["A"], "frisch")
        self.assertEqual(self.v.glaeser.naechstes, "A")

    def test_ohne_auffangglaeser_in_der_config(self):
        self.v.glaeser = None
        self.assertIsNone(self.v.glaeser_zustand())
        self.assertRaises(ValueError, self.v.naechstes_glas)
        self.assertRaises(ValueError, self.v.glas_getauscht, "A")


class FakeSetup:
    remote_set_step_mode = setup_modul.Setup.remote_set_step_mode
    remote_auffangglaeser = setup_modul.Setup.remote_auffangglaeser
    remote_glas_getauscht = setup_modul.Setup.remote_glas_getauscht
    _glas_ventil = setup_modul.Setup._glas_ventil

    def __init__(self, devices=None):
        self.step_mode = True
        self.state = Paused
        self.log = Logger(namespace="test")
        self._devices = devices or {}


class SetupTests(unittest.TestCase):
    def test_dauerbetrieb_schalter(self):
        s = FakeSetup()
        self.assertEqual(s.remote_set_step_mode(False), {"step_mode": False})
        self.assertEqual(s.remote_set_step_mode("true"), {"step_mode": True})
        self.assertEqual(s.remote_set_step_mode("0"), {"step_mode": False})

    def test_zurueck_in_den_schrittmodus_macht_aus_ready_paused(self):
        s = FakeSetup()
        s.step_mode, s.state = False, Ready          # Dauerbetrieb, Schlange leergelaufen
        s.remote_set_step_mode(True)
        self.assertEqual(s.state, Paused)            # sonst taete "Start Experiments" nichts
        s.step_mode, s.state = False, Busy           # ein laufender Versuch bleibt unberuehrt
        s.remote_set_step_mode(True)
        self.assertEqual(s.state, Busy)

    def test_glaeser_ueber_das_setup(self):
        ventil = Ventil(Path(tempfile.mkdtemp()) / "glaeser.json")
        s = FakeSetup({"pump1": object(), "ventil_waste": ventil})
        self.assertEqual(s.remote_auffangglaeser()["naechstes"], "A")
        ventil.naechstes_glas()
        Device.final_commands(ventil)
        self.assertEqual(s.remote_glas_getauscht("A")["A"], "frisch")
        self.assertIsNone(FakeSetup().remote_auffangglaeser())
        self.assertRaises(Exception, FakeSetup().remote_glas_getauscht, "A")

    def test_paused_hat_nie_ein_laufendes_experiment(self):
        s = FakeSetup()
        s.step_mode = False
        self.assertIsNone(Paused(s).get_current_experiment())


class ConfigTests(unittest.TestCase):
    def test_messstand2_posthandling_beginnt_mit_dem_glas(self):
        for name in ("config.messstand2.yml", "config.messstand2.dummy.yml"):
            config = yaml.safe_load((ROOT / name).read_text(encoding="utf-8"))
            self.assertIs(config["devices"]["ventil_waste"]["auffangglaeser"], True, name)
            commands = config["experiments"]["posthandling"]["commands"]
            self.assertEqual(commands[0], ["post_glas", {}], name)             # gewartet wird VOR dem ersten Schritt
            self.assertNotIn("post_ventil", [c[0] for c in commands], name)    # kein Umschalten mitten im Versuch
            self.assertEqual(config["experiments"]["post_glas"]["commands"],
                             [["ventil_waste", "naechstes_glas", [], {}]], name)
            self.assertIs(config["step_mode"], True, name)                     # Dauerbetrieb nur per Schalter

    def test_messstand1_hat_keine_auffangglaeser(self):
        for name in ("config.yml", "config.dummy.yml"):
            config = yaml.safe_load((ROOT / name).read_text(encoding="utf-8"))
            self.assertFalse(any(d.get("auffangglaeser") for d in config["devices"].values()), name)
            self.assertNotIn("post_glas", config["experiments"], name)
