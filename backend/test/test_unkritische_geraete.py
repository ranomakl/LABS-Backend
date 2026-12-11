# -*- test-case-name: backend.test.test_unkritische_geraete -*-
"""Vorgabe 11.12.2026: Ein Versuch bricht nur ab, wenn eine PUMPE oder eine STROMQUELLE ausfaellt (Zustand
Error / Shutdown). Faellt ein anderes Geraet aus (microGC, Bronkhorst, Liquiline, Ventil ...), laeuft der Versuch
ohne dieses Geraet weiter und endet regulaer (Finished), der Ausfall steht im Log und in lauf.json.
Ohne Hardware, mit simulierter Uhr.
Lauf: python -m twisted.trial backend.test.test_unkritische_geraete"""
import gc
import importlib
import json
from pathlib import Path
from types import SimpleNamespace

import yaml
from twisted.internet import task, defer
from twisted.trial import unittest

from backend.commands import commandstate
from backend.conditions import conditions as conditions_module
from backend.conditions.conditionhandler import ConditionHandler
from backend.conditions.conditions import TimeCondition
from backend.devices import devicestate
from backend.devices.base import AbstractBaseDevice, DeviceAndChannelBase
from backend.devices.helpers_exceptions import DeviceErrorError
from backend.experiments import experimentstates
from backend.experiments.experiment import Experiment, Subexperiment
from backend.test.test_fehlerpfad_verbindungsverlust import FakeDevice, FakeProtocol, lost_connection, OFF

ROOT = Path(__file__).resolve().parents[2]


class KritischeTreiberTests(unittest.TestCase):
    """Welche Treiber als kritisch gelten: Pumpen und Stromquellen, sonst keiner."""
    KRITISCH = ("longer_wt600", "longer_bt100_1f", "joyit_dpm86", "tdk_lambda_zplus", "ismatec_reglo_icc", "eldex_optos")
    NICHT_KRITISCH = ("bronkhorst_mfc", "inficon_microgc_fusion", "endress_hauser_liquiline", "knauer_azura_vu_4_1",
                      "raspi_gpio_relay_valve")

    def test_vorgabe_der_treiber(self):
        self.assertFalse(DeviceAndChannelBase.kritisch)
        for driver in self.KRITISCH:
            self.assertTrue(importlib.import_module(f"backend.drivers.{driver}").Device.kritisch, driver)
        for driver in self.NICHT_KRITISCH:
            self.assertFalse(importlib.import_module(f"backend.drivers.{driver}").Device.kritisch, driver)

    def test_configs(self):
        """Jedes Geraet der Configs: kritisch genau dann, wenn Pumpe oder Stromquelle. Die Low-Flow-Pumpe haengt
        an einem Relais (Treiber raspi_gpio_relay_valve) und ist per `kritisch: true` als Pumpe markiert."""
        for name in ("config.yml", "config.dummy.yml", "config.messstand2.yml", "config.messstand2.dummy.yml"):
            devices = yaml.safe_load((ROOT / name).read_text(encoding="utf-8"))["devices"]
            for geraet, eintrag in devices.items():
                treiber = importlib.import_module(f"backend.drivers.{eintrag['driver']}").Device
                kritisch = eintrag.get("kritisch", treiber.kritisch)
                self.assertIsInstance(kritisch, bool, f"{name}: {geraet}")
                erwartet = treiber.__module__.rsplit(".", 1)[1] in self.KRITISCH or geraet == "lowflow_pumpe"
                self.assertEqual(kritisch, erwartet, f"{name}: {geraet} kritisch={kritisch}")


class _Basis(unittest.TestCase):
    def setUp(self):
        self.clock = task.Clock()
        self.patch(commandstate.CommandState, "callLater", self.clock.callLater)
        self.patch(devicestate.DeviceState, "callLater", self.clock.callLater)
        self.patch(devicestate, "reactor", self.clock)
        self.patch(AbstractBaseDevice, "callLater", self.clock.callLater)
        self.patch(conditions_module, "reactor", self.clock)
        self.patch(Experiment, "write_report", lambda self: None)
        self.pump = self.geraet("127.0.0.1:1", kritisch=True)
        self.gc_ = self.geraet("127.0.0.1:2", kritisch=False)        # steht fuer microGC / Bronkhorst / Liquiline
        self.setup = SimpleNamespace(conditionhandler=ConditionHandler(), config={"log_level": "warn"})
        for dev in (self.pump, self.gc_):
            dev.conditionhandler = self.setup.conditionhandler
            self.setup.conditionhandler.add_observable(dev)
        self.factory = SimpleNamespace(experiment_observable_details=[], setup=self.setup, experiment_name="test")
        self.ergebnis = []

    def geraet(self, adresse, kritisch):
        dev = FakeDevice(adresse)
        dev.kritisch = kritisch
        dev._state = devicestate.Ready(dev)
        dev.protocol = FakeProtocol(dev, self.clock)
        dev.connect = lambda: defer.Deferred()                        # kein Reconnect im Test
        return dev

    def experiment(self, commands, devices=None, klasse=Experiment, name="unkritisch"):
        devices = devices or {"pump": self.pump, "gc": self.gc_}
        exp = klasse(self.factory, commands, name, devices, {}, [], f"Test {name}", [])
        return exp

    def starten(self, exp):
        exp.execute().addCallbacks(lambda state: self.ergebnis.append(state), lambda f: self.ergebnis.append(f.value))

    def tearDown(self):
        gc.collect()
        self.flushLoggedErrors()

    def advance(self, seconds, step=0.1):
        for _ in range(int(round(seconds / step))):
            self.clock.advance(step)


class UnkritischesGeraetFaelltAusTests(_Basis):
    def lauf(self, pump_s=60, gc_s=600):
        exp = self.experiment([(self.pump.busy, [TimeCondition("Pumpe", pump_s)], {}),
                               (self.gc_.busy, [TimeCondition("GC", gc_s)], {})])
        self.starten(exp)
        return exp

    def test_versuch_laeuft_weiter_und_endet_regulaer(self):
        exp = self.lauf()
        self.advance(10)
        lost_connection(self.gc_)
        self.assertIs(self.gc_.state, devicestate.Error)
        self.assertIs(exp.state, experimentstates.Running, "nicht kritisches Geraet darf den Versuch nicht abbrechen")
        self.assertNotIn(OFF, self.pump.protocol.writes[1:], "die Pumpe darf nicht gestoppt werden")
        self.advance(60)                                              # Pumpe fertig -> Versuch zu Ende
        self.assertIs(exp.state, experimentstates.Finished)
        self.assertEqual(self.ergebnis, [experimentstates.Finished])
        self.assertIn(OFF, self.pump.protocol.writes, "am Ende wird die Pumpe regulaer abgeschaltet")
        lauf = json.loads((exp.log_path / "lauf.json").read_text())
        self.assertEqual(lauf["final_state"], "Finished")
        self.assertEqual([a["geraet"] for a in lauf["ausfaelle"]], ["gc"])
        self.assertEqual(lauf["ausfaelle"][0]["zustand"], "Error")

    def test_ausfall_wenn_der_versuch_nur_noch_auf_dieses_geraet_wartet(self):
        """Pumpe ist fertig und wartet, das GC haette noch 9 min zu tun und faellt aus -> Versuch endet sofort
        regulaer statt fuer immer zu haengen."""
        exp = self.lauf(pump_s=60, gc_s=600)
        self.advance(70)
        self.assertIs(exp.state, experimentstates.Running)
        self.assertIs(self.pump.state, devicestate.Waiting)
        lost_connection(self.gc_)
        self.advance(2)
        self.assertIs(exp.state, experimentstates.Finished)
        self.assertEqual(self.ergebnis, [experimentstates.Finished])

    def test_shutdown_eines_unkritischen_geraets(self):
        exp = self.lauf()
        self.gc_.state = devicestate.Shutdown
        self.assertIs(exp.state, experimentstates.Running)
        self.advance(70)
        self.assertIs(exp.state, experimentstates.Finished)

    def test_wiederverbundenes_geraet_wird_nicht_mehr_abgewartet(self):
        exp = self.lauf()
        lost_connection(self.gc_)
        self.gc_.protocol = FakeProtocol(self.gc_, self.clock)
        self.gc_.stateobject = devicestate.Initializing(self.gc_)     # wie nach connection_done
        self.gc_.state = devicestate.Ready
        self.advance(70)
        self.assertIs(exp.state, experimentstates.Finished)

    def test_befehl_an_ausgefallenes_geraet_wird_uebersprungen(self):
        """Geraet ist schon vor dem Start im Error-Zustand (kein Update im Lauf): seine Befehle werden
        uebersprungen, der Rest laeuft."""
        self.gc_.state = devicestate.Error
        exp = self.lauf()
        self.assertIs(exp.state, experimentstates.Running)
        self.assertEqual(list(exp.ausgefallen.values()), ["gc"])
        self.advance(70)
        self.assertIs(exp.state, experimentstates.Finished)

    def test_fehler_eines_befehls_an_gesundes_geraet_bleibt_ein_fehler(self):
        def kaputt():
            raise RuntimeError("Programmierfehler")
        self.pump.kaputt = kaputt
        exp = self.experiment([(self.pump.busy, [TimeCondition("Pumpe", 60)], {}), (kaputt, [], {})])
        self.assertRaises(RuntimeError, exp.execute)


class KritischesGeraetFaelltAusTests(_Basis):
    def test_pumpe_bricht_weiterhin_ab(self):
        exp = self.experiment([(self.pump.busy, [TimeCondition("Pumpe", 600)], {}),
                               (self.gc_.busy, [TimeCondition("GC", 600)], {})])
        self.starten(exp)
        self.advance(5)
        lost_connection(self.pump)
        self.assertIs(exp.state, experimentstates.Failed)
        self.advance(1)
        self.assertIn(OFF, self.gc_.protocol.writes, "die uebrigen Geraete werden abgeschaltet")
        self.assertEqual(len(self.ergebnis), 1)
        self.assertEqual(json.loads((exp.log_path / "lauf.json").read_text())["final_state"], "Failed")

    def test_pumpe_faellt_nach_dem_gc_aus(self):
        exp = self.experiment([(self.pump.busy, [TimeCondition("Pumpe", 600)], {}),
                               (self.gc_.busy, [TimeCondition("GC", 600)], {})])
        self.starten(exp)
        lost_connection(self.gc_)
        self.assertIs(exp.state, experimentstates.Running)
        lost_connection(self.pump)
        self.assertIs(exp.state, experimentstates.Failed)

    def test_geraet_ohne_angabe_gilt_als_kritisch(self):
        """Ein Objekt ohne das Attribut (z.B. ein fremder Treiber) wird vorsichtshalber wie bisher behandelt."""
        exp = self.experiment([])
        class Fremd:
            state = devicestate.Error
        self.assertFalse(exp._ist_ausgefallen(Fremd()))


class NurUnkritischeGeraeteTests(_Basis):
    def test_alle_geraete_ausgefallen_bricht_ab(self):
        """Versuch nur mit dem GC (z.B. kolbe_gc_messung): faellt es aus, ist nichts mehr uebrig -> Failed."""
        exp = self.experiment([(self.gc_.busy, [TimeCondition("GC", 600)], {})], devices={"gc": self.gc_})
        self.starten(exp)
        lost_connection(self.gc_)
        self.assertIs(exp.state, experimentstates.Failed)

    def test_unterroutine_nur_mit_ausgefallenem_geraet_haelt_die_kette_nicht_auf(self):
        """Kette: Unterroutine nur mit dem GC, danach die Pumpe. Faellt das GC in der Unterroutine aus, endet die
        Unterroutine, und die Pumpe laeuft danach wie geplant."""
        sub = self.experiment([(self.gc_.busy, [TimeCondition("GC", 600)], {})], devices={"gc": self.gc_},
                              klasse=Subexperiment, name="sub")
        haupt = Experiment(self.factory, [sub, (self.pump.busy, [TimeCondition("Pumpe", 60)], {})], "haupt",
                           {"pump": self.pump, "gc": self.gc_}, {}, [], "Test haupt", [sub])
        self.starten(haupt)
        self.advance(5)
        lost_connection(self.gc_)
        self.advance(2)
        self.assertIs(sub.state, experimentstates.Finished)
        self.assertIs(haupt.state, experimentstates.Running)
        self.assertIs(self.pump.state, devicestate.Busy)
        self.advance(70)
        self.assertIs(haupt.state, experimentstates.Finished)
        self.assertEqual(self.ergebnis, [experimentstates.Finished])
