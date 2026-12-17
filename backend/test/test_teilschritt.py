# -*- test-case-name: backend.test.test_teilschritt -*-
"""17.12.2026: Monitoring im Gesamtversuch - das Backend meldet den laufenden Teilschritt der Kette
(station_overview, get_updates) und liefert bei `teilschritt_plots: true` nur dessen Observablen ab dessen Start."""
from pathlib import Path
from types import SimpleNamespace

import yaml
from twisted.trial import unittest

from backend.setup.setup import Setup

ROOT = Path(__file__).resolve().parents[2]


def _zustand(name):
    return type(name, (), {})


def _schritt(name, zustand, started=None, parameters=None, commands=(), observables=()):
    return SimpleNamespace(factory=SimpleNamespace(experiment_name=name), state=_zustand(zustand),
                           starting_time=started, parameters=parameters or {}, commands=list(commands),
                           observable_details=list(observables), id=name)


class _Geraet:
    def __init__(self):
        self.abfragen = []

    def get_updates(self, observable, von, bis):
        self.abfragen.append((observable, von))
        return [(von, 1.0)]


class _Setup:
    """Nur was remote_get_updates / _teilschritt brauchen - ohne Geraete, Reaktor und Zustandsmaschine."""
    MAX_UPDATES_PER_OBSERVABLE = Setup.MAX_UPDATES_PER_OBSERVABLE
    _TIME_UNITS_S = Setup._TIME_UNITS_S
    _planned_duration_s = Setup._planned_duration_s
    _schritt_dauer_s = Setup._schritt_dauer_s
    _laufender_schritt = staticmethod(Setup._laufender_schritt)
    _teilschritt = Setup._teilschritt
    remote_get_updates = Setup.remote_get_updates

    def __init__(self, experiment, geraete):
        self.current_experiment = experiment
        self.devices_and_channels = geraete


def _setup(experiment, geraete):
    return _Setup(experiment, geraete)


def _kette(plots=True):
    post = _schritt("posthandling", "Running", started=5000.0, commands=[
        _schritt("post_umpumpen", "Finished"), ("befehl", [], {}), _schritt("post_reaktor_leeren", "Running"),
        _schritt("post_n2_spuelung", "Waiting")], observables=[["anolyte_pump", "speed_rpm", "int", "rpm"]])
    elektrolyse = _schritt("gv_elektrolyse_gc", "Finished", started=1000.0, parameters={"minutes": ["30", "min"]},
                           observables=[["psu1", "current", "float", "A"]])
    return SimpleNamespace(
        id="V1", starting_time=100.0, parameters={"minutes": ["30", "min"], "rate": ["10", "mL/min"]},
        factory=SimpleNamespace(experiment_name="gesamtversuch_1k", teilschritt_plots=plots),
        commands=[_schritt("ansatz_neu", "Finished"), elektrolyse, post],
        observable_details=[["psu1", "current", "float", "A"], ["anolyte_pump", "speed_rpm", "int", "rpm"]])


class TeilschrittTests(unittest.TestCase):
    def test_laufender_teilschritt_mit_unterschritt(self):
        setup = _setup(_kette(), {})
        info = setup._teilschritt(setup.current_experiment)
        self.assertEqual((info["name"], info["nummer"], info["anzahl"], info["started"]), ("posthandling", 3, 3, 5000.0))
        self.assertEqual(info["unterschritt"], {"name": "post_reaktor_leeren", "nummer": 2, "anzahl": 3})
        self.assertIsNone(info["planned_end"])           # Post-Handling hat keine feste Dauer

    def test_geplantes_ende_nur_mit_minutes(self):
        kette = _kette()
        kette.commands[1].state, kette.commands[2].state = _zustand("Running"), _zustand("Waiting")
        setup = _setup(kette, {})
        info = setup._teilschritt(kette)
        self.assertEqual((info["name"], info["nummer"], info["planned_duration_s"], info["planned_end"]),
                         ("gv_elektrolyse_gc", 2, 1800.0, 2800.0))
        self.assertIsNone(info["unterschritt"])

    def test_routine_ohne_unterroutinen(self):
        einfach = SimpleNamespace(id="E", starting_time=1.0, parameters={}, commands=[("befehl", [], {})],
                                  factory=SimpleNamespace(experiment_name="elektrolyse"), observable_details=[])
        setup = _setup(einfach, {})
        self.assertIsNone(setup._teilschritt(einfach))
        self.assertIsNone(setup._teilschritt(None))
        antwort = setup.remote_get_updates()
        self.assertEqual((antwort["plot_key"], antwort["teilschritt"]), ("E", None))

    def test_get_updates_zeigt_nur_den_teilschritt(self):
        pumpe, netzteil = _Geraet(), _Geraet()
        setup = _setup(_kette(), {"anolyte_pump": pumpe, "psu1": netzteil})
        antwort = setup.remote_get_updates()
        self.assertEqual(antwort["plot_key"], "V1/3")
        self.assertEqual(antwort["current_experiment"], "V1")
        self.assertEqual(antwort["experiment_started"], 100.0)
        self.assertEqual(set(antwort["updates"]), {"anolyte_pump"})        # nur die Observablen des Teilschritts
        self.assertEqual(pumpe.abfragen, [("speed_rpm", 4999.0)])           # Historie ab SEINEM Start
        self.assertEqual(netzteil.abfragen, [])
        pumpe.abfragen.clear()
        setup.remote_get_updates(from_timestamp="6000")                     # laufende Abfrage: Zeitstempel bleibt
        self.assertEqual(pumpe.abfragen, [("speed_rpm", 6000.0)])

    def test_ohne_teilschritt_plots_bleibt_alles_wie_bisher(self):
        pumpe, netzteil = _Geraet(), _Geraet()
        setup = _setup(_kette(plots=False), {"anolyte_pump": pumpe, "psu1": netzteil})
        antwort = setup.remote_get_updates()
        self.assertEqual(antwort["plot_key"], "V1")
        self.assertEqual(antwort["teilschritt"]["name"], "posthandling")    # die Anzeige gibt es trotzdem
        self.assertEqual(set(antwort["updates"]), {"anolyte_pump", "psu1"})
        self.assertEqual(netzteil.abfragen, [("current", 99.0)])

    def test_config_schaltet_es_nur_fuer_die_gesamtroutinen_ein(self):
        for name in ("config.messstand2.yml", "config.messstand2.dummy.yml"):
            experiments = yaml.safe_load((ROOT / name).read_text(encoding="utf-8"))["experiments"]
            an = sorted(n for n, e in experiments.items() if e.get("teilschritt_plots"))
            self.assertEqual(an, ["gesamtversuch_1k", "gesamtversuch_1k_ohne_gc"])
