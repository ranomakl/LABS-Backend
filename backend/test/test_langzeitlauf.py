# -*- test-case-name: backend.test.test_langzeitlauf -*-
"""Langzeit-Routine (Block `aufzeichnung:` mit log_level und zwischenspeichern_min, 01.12.2026): waehrend des
Laufs nur Warnungen im Lauf-Ordner und in den Backend-Logs, danach wieder alles; values.json schon waehrend
des Laufs vorhanden; eine Routine OHNE den Block bleibt unveraendert."""
import json
import os
import tempfile

from twisted.logger import Logger, LogLevel, LogLevelFilterPredicate
from twisted.trial import unittest

from backend.experiments.experimentfactory import ExperimentFactory
from backend.setup import setup as setup_modul


class FakeDevice:
    def __init__(self):
        self.subscribers = []
        self.state = None
    def subscribe(self, observer): self.subscribers.append(observer)
    def unsubscribe(self, observer): self.subscribers.remove(observer)
    def befehl(self, **kwargs): pass


class FakeSetup:
    set_log_level = setup_modul.Setup.set_log_level

    def __init__(self, devices):
        self.devices_and_channels = devices
        self.experimentfactories = {}
        self.config = {"log_level": "info"}
        self.conditionhandler = None


def _config(aufzeichnung=None):
    config = {"conditions": None, "stopconditions": None, "parameters": None,
              "observables": [["geraet", "wert", "float", "V"]], "commands": [["geraet", "befehl", [], {}]]}
    if aufzeichnung is not None:
        config["aufzeichnung"] = aufzeichnung
    return config


LANG = {"takt_s": 5, "mittelwert": True, "log_level": "warn", "zwischenspeichern_min": 5}


class LangzeitlaufTests(unittest.TestCase):
    def setUp(self):
        self.alt = os.getcwd()
        os.chdir(tempfile.mkdtemp())
        self.addCleanup(os.chdir, self.alt)
        self.predicate = LogLevelFilterPredicate(defaultLogLevel=LogLevel.info)
        vorher = getattr(setup_modul.initialize_logger, "filter_predicate", None)
        setup_modul.initialize_logger.filter_predicate = self.predicate
        self.addCleanup(setattr, setup_modul.initialize_logger, "filter_predicate", vorher)
        self.geraet = FakeDevice()
        self.setup = FakeSetup({"geraet": self.geraet})
        self.geraete_log = Logger(namespace="Geraet X on /dev/ttyUSB0")

    def _lauf(self, aufzeichnung, name):
        exp = ExperimentFactory(self.setup, _config(aufzeichnung), "routine").get_experiment(name)
        exp.write_report = lambda: None
        exp.start_log_observer()
        exp.starting_time = 1000.0
        self.geraet.subscribe(exp)
        return exp

    def _global(self, namespace):
        return self.predicate.logLevelForNamespace(namespace)

    def test_langzeitlauf_drosselt_logs_und_speichert_zwischen(self):
        exp = self._lauf(LANG, "lang1")
        self.assertEqual(self._global("Geraet X on /dev/ttyUSB0"), LogLevel.warn)     # Backend-Logs gedrosselt
        self.assertEqual(self._global(exp.log_name), LogLevel.info)                   # Experiment selbst bleibt
        self.assertEqual(self._global("Experimental Setup"), LogLevel.info)
        self.assertTrue(exp._zwischenspeichern.running)
        for i in range(40):
            self.geraete_log.info("Wrote Befehl {i} to device.", i=i)
            exp.update(self.geraet, "wert", float(i), 1000.0 + i * 0.5)
        self.geraete_log.warn("Geraet antwortet nicht")
        exp.log.info("Zeile des Experiments")
        exp._save_observed_updates(zwischenstand=True)                                # wie der 5-min-Takt
        zwischen = json.load(open(exp.log_path / "values.json"))
        self.assertGreater(len(zwischen["geraet"]["wert"]), 1)
        self.assertFalse((exp.log_path / "values.json.tmp").exists())
        exp.finishing_time = 1020.0
        exp.finish_experiment()
        self.assertFalse(exp._zwischenspeichern.running)
        self.assertEqual(self._global("Geraet X on /dev/ttyUSB0"), LogLevel.info)     # danach wieder alles
        text = (exp.log_path / "log.txt").read_text()
        self.assertNotIn("Wrote Befehl", text)
        self.assertIn("Geraet antwortet nicht", text)
        self.assertIn("Zeile des Experiments", text)
        werte = json.load(open(exp.log_path / "values.json"))["geraet"]["wert"]
        self.assertEqual(werte[0], [1000.0, 0.0])
        self.assertEqual(werte[-1], [1019.5, 39.0])                                   # Endstand unveraendert
        self.assertLess(len(werte), 10)
        lauf = json.load(open(exp.log_path / "lauf.json"))
        self.assertEqual(lauf["aufzeichnung"]["takt_s"], 5.0)

    def test_routine_ohne_block_unveraendert(self):
        exp = self._lauf(None, "normal1")
        self.assertEqual(self._global("Geraet X on /dev/ttyUSB0"), LogLevel.info)
        self.assertIsNone(exp._zwischenspeichern)
        for i in range(40):
            self.geraete_log.info("Wrote Befehl {i} to device.", i=i)
            exp.update(self.geraet, "wert", float(i), 1000.0 + i * 0.5)
        exp.finishing_time = 1020.0
        exp.finish_experiment()
        self.assertIn("Wrote Befehl 39", (exp.log_path / "log.txt").read_text())
        self.assertEqual(len(json.load(open(exp.log_path / "values.json"))["geraet"]["wert"]), 40)
        self.assertIsNone(json.load(open(exp.log_path / "lauf.json"))["aufzeichnung"])
