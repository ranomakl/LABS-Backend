# -*- test-case-name: backend.test.test_unkritische_geraete -*-
"""Vorgabe 11.12.2026: Ein Versuch bricht nur ab, wenn eine PUMPE oder eine STROMQUELLE ausfaellt (Zustand
Error / Shutdown). Faellt ein anderes Geraet aus (microGC, Bronkhorst, Liquiline, Ventil ...), laeuft der Versuch
ohne dieses Geraet weiter und endet regulaer (Finished), der Ausfall steht im Log und in lauf.json.
Ohne Hardware, mit simulierter Uhr.
Lauf: python -m twisted.trial backend.test.test_unkritische_geraete"""
import gc
import importlib
import json
import time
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
        self.patch(Experiment, "callLater", self.clock.callLater)
        self.patch(time, "time", lambda: 1_800_000_000.0 + self.clock.seconds())   # Laufzeit = simulierte Uhr
        self.pump = self.geraet("127.0.0.1:1", kritisch=True)
        self.gc_ = self.geraet("127.0.0.1:2", kritisch=False)        # steht fuer microGC / Bronkhorst / Liquiline
        self.setup = SimpleNamespace(conditionhandler=ConditionHandler(), config={"log_level": "warn"})
        for dev in (self.pump, self.gc_):
            dev.conditionhandler = self.setup.conditionhandler
            self.setup.conditionhandler.add_observable(dev)
        self.factory = SimpleNamespace(experiment_observable_details=[], setup=self.setup, experiment_name="test")
        self.ergebnis = []

    def geraet(self, adresse, kritisch, klasse=FakeDevice):
        dev = klasse(adresse)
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

    def test_geraet_bleibt_bis_zum_ende_weg(self):
        exp = self.lauf()
        lost_connection(self.gc_)                                     # keine Wiederverbindung (connect haengt)
        self.advance(70)
        self.assertIs(exp.state, experimentstates.Finished)
        self.assertEqual(list(exp.ausgefallen.values()), ["gc"])

    def test_befehl_an_ausgefallenes_geraet_wird_uebersprungen(self):
        """Geraet ist schon vor dem Start im Error-Zustand (kein Update im Lauf): seine Befehle werden
        uebersprungen, der Rest laeuft."""
        self.gc_.state = devicestate.Error
        self.gc_.protocol.answers = False                             # bleibt stumm, kommt nicht zurueck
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


class MessGeraet(FakeDevice):
    """Nicht kritisches Geraet mit den drei Befehlsarten: einmalig (nullen), Sollwert, Messung ueber eine Dauer."""
    NICHT_WIEDERHOLEN = ("nullen",)

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.aufrufe = []

    def nullen(self):
        self.aufrufe.append("nullen")
        return self.write("READ")

    def sollwert(self, wert):
        self.aufrufe.append(("sollwert", wert))
        return self.write("READ")

    def messen(self, minutes):
        self.aufrufe.append(("messen", round(float(minutes), 2)))
        return self.busy(TimeCondition("Messung", 60 * float(minutes)))


class WiederHochfahrenTests(_Basis):
    """15.12.2026: nicht kritische Geraete fahren nach einem Ausfall selbst wieder hoch (devicestate.Error)."""

    def stumm(self, dev):
        """Geraet antwortet nicht mehr (Verbindung steht): der naechste Befehl laeuft in Timeouts -> Error."""
        dev.protocol.answers = False
        dev.write("READ").deferred_result.addErrback(lambda f: None)
        self.advance(60)
        self.assertIs(dev.state, devicestate.Error)

    def test_unkritisches_geraet_faehrt_wieder_hoch(self):
        self.stumm(self.gc_)
        self.gc_.protocol.answers = True
        vorher = len(self.gc_.protocol.writes)
        self.advance(400)
        self.assertIs(self.gc_.state, devicestate.Ready)
        self.assertIn(OFF, self.gc_.protocol.writes[vorher:], "initial_commands muessen gelaufen sein")
        self.gc_.write("READ")                                         # und es nimmt wieder Befehle an
        self.advance(1)
        self.assertIs(self.gc_.state, devicestate.Ready)

    def test_abstand_waechst_solange_das_geraet_stumm_bleibt(self):
        self.gc_._wiederbelebungen = 0
        self.stumm(self.gc_)
        self.advance(900)
        self.assertIs(self.gc_.state, devicestate.Error)
        self.assertGreaterEqual(self.gc_._wiederbelebungen, 3)
        self.assertLessEqual(self.gc_._wiederbelebungen, 8, "kein Dauerfeuer: Abstand verdoppelt sich bis 300 s")
        self.assertEqual(self.gc_.naechste_wiederbelebung_s(), min(15 * 2 ** self.gc_._wiederbelebungen, 300))
        self.gc_.protocol.answers = True
        self.advance(400)
        self.assertIs(self.gc_.state, devicestate.Ready)

    def test_kritisches_geraet_bleibt_im_error(self):
        self.stumm(self.pump)
        self.pump.protocol.answers = True
        self.advance(900)
        self.assertIs(self.pump.state, devicestate.Error)


class WiederaufnahmeTests(_Basis):
    """15.12.2026: das wieder erreichbare Geraet wird im laufenden Versuch wieder benutzt."""

    def setUp(self):
        super().setUp()
        self.mess = self.geraet("127.0.0.1:3", kritisch=False, klasse=MessGeraet)
        self.mess.conditionhandler = self.setup.conditionhandler
        self.setup.conditionhandler.add_observable(self.mess)

    def lauf(self, pump_s=600, mess_min=5):
        exp = self.experiment([(self.mess.nullen, [], {}), (self.mess.sollwert, [], {"wert": 20}),
                               (self.mess.messen, [], {"minutes": str(mess_min)}),
                               (self.pump.busy, [TimeCondition("Pumpe", pump_s)], {})],
                              devices={"pump": self.pump, "mess": self.mess})
        self.starten(exp)
        return exp

    def test_befehle_werden_wiederholt_zeit_gekuerzt_einmaliges_nicht(self):
        exp = self.lauf()
        self.advance(60)
        self.assertEqual(self.mess.aufrufe, ["nullen", ("sollwert", 20), ("messen", 5.0)])
        lost_connection(self.mess)
        self.assertIs(exp.state, experimentstates.Running)
        self.advance(60)
        self.mess.connection_done(FakeProtocol(self.mess, self.clock))     # Wiederverbindung nach 1 min Ausfall
        self.advance(5)
        self.assertEqual([a if isinstance(a, str) else a[0] for a in self.mess.aufrufe[3:]], ["sollwert", "messen"],
                         "Sollwert wieder gesetzt, Messung neu gestartet, Zaehler nicht noch einmal genullt")
        self.assertLess(abs(self.mess.aufrufe[-1][1] - 3.0), 0.05, "Messung nur noch ueber die Restzeit")
        self.assertEqual(exp.ausgefallen, {})
        self.assertIs(self.mess.state, devicestate.Busy)
        self.advance(180)
        self.assertIs(self.mess.state, devicestate.Waiting, "das Geraet wird am Ende wieder abgewartet")
        self.assertIs(exp.state, experimentstates.Running)
        self.advance(300)
        self.assertIs(exp.state, experimentstates.Finished)
        lauf = json.loads((exp.log_path / "lauf.json").read_text())
        self.assertEqual(len(lauf["ausfaelle"]), 1)
        self.assertLess(abs(lauf["ausfaelle"][0]["wieder_da"] - lauf["ausfaelle"][0]["zeit"] - 60), 2)

    def test_versuch_wartet_am_ende_auf_das_wieder_aufgenommene_geraet(self):
        """Pumpe ist nach 2 min fertig, die Messung dauert 5 min: nach Ausfall und Rueckkehr endet der Versuch
        wie ohne Ausfall nach 5 min - nicht frueher (Messung abgeschnitten) und nicht spaeter."""
        exp = self.lauf(pump_s=120, mess_min=5)
        self.advance(30)
        lost_connection(self.mess)
        self.advance(30)
        self.mess.connection_done(FakeProtocol(self.mess, self.clock))
        self.advance(200)                                             # t = 260 s: Pumpe fertig, Messung laeuft
        self.assertIs(exp.state, experimentstates.Running)
        self.advance(45)                                              # t = 305 s
        self.assertIs(exp.state, experimentstates.Finished)

    def test_rueckkehr_nach_abgelaufener_zeit_haelt_das_ende_nicht_auf(self):
        """Das Geraet kommt zurueck, als seine Messzeit schon um ist: der Befehl entfaellt, der Versuch endet
        mit der Pumpe."""
        exp = self.lauf(pump_s=120, mess_min=1)
        self.advance(10)
        lost_connection(self.mess)
        self.advance(80)
        self.mess.connection_done(FakeProtocol(self.mess, self.clock))
        self.advance(5)
        self.assertEqual(len([a for a in self.mess.aufrufe if a[0] == "messen"]), 1)
        self.assertEqual(exp.ausgefallen, {})
        self.advance(30)
        self.assertIs(exp.state, experimentstates.Finished)

    def test_zweiter_ausfall_und_zweite_rueckkehr(self):
        exp = self.lauf()
        for _ in range(2):
            self.advance(30)
            lost_connection(self.mess)
            self.advance(30)
            self.mess.connection_done(FakeProtocol(self.mess, self.clock))
            self.advance(5)
        self.assertEqual([a for a in self.mess.aufrufe if a == "nullen"], ["nullen"])
        self.assertEqual(len([a for a in self.mess.aufrufe if a[0] == "messen"]), 3)
        self.assertEqual(len(exp.ausfaelle), 2)
        self.assertTrue(all("wieder_da" in a for a in exp.ausfaelle))
        self.advance(600)
        self.assertIs(exp.state, experimentstates.Finished)

    def test_rueckkehr_nach_timeouts_ohne_verbindungsverlust(self):
        """Der Laborfall microGC: Verbindung steht, das Geraet antwortet eine Weile nicht."""
        exp = self.lauf()
        self.advance(10)
        self.mess.protocol.answers = False
        self.mess.state = devicestate.Error                                # Befehl endgueltig unbeantwortet
        self.assertEqual(list(exp.ausgefallen.values()), ["mess"])
        self.advance(40)
        self.assertIs(self.mess.state, devicestate.Error)
        self.mess.protocol.answers = True
        self.advance(120)
        self.assertEqual(exp.ausgefallen, {})
        self.assertEqual(self.mess.aufrufe[-1][0], "messen")
        self.advance(600)
        self.assertIs(exp.state, experimentstates.Finished)

    def test_nach_dem_versuchsende_passiert_nichts_mehr(self):
        exp = self.lauf(pump_s=60, mess_min=1)
        lost_connection(self.mess)
        self.advance(70)
        self.assertIs(exp.state, experimentstates.Finished)
        n = len(self.mess.aufrufe)
        self.mess.connection_done(FakeProtocol(self.mess, self.clock))
        self.advance(10)
        self.assertEqual(len(self.mess.aufrufe), n)


class WiederaufnahmeRegelTests(unittest.TestCase):
    """Was je Befehl wiederholt wird (device.wiederaufnahme)."""

    def test_vorgabe(self):
        dev = MessGeraet("127.0.0.1:9")
        self.assertIsNone(dev.wiederaufnahme("nullen", [], {}, 10))
        self.assertEqual(dev.wiederaufnahme("sollwert", [], {"wert": 20}, 10), ([], {"wert": 20}))
        self.assertEqual(dev.wiederaufnahme("messen", [], {"minutes": "5"}, 120), ([], {"minutes": 3.0}))
        self.assertIsNone(dev.wiederaufnahme("messen", [], {"minutes": 5}, 300))
        self.assertEqual(dev.wiederaufnahme("x", [1], {"minutes": "0;10"}, 60), ([1], {"minutes": "0;10"}))

    def test_bronkhorst_nullt_den_zaehler_nicht_noch_einmal(self):
        mfc = importlib.import_module("backend.drivers.bronkhorst_mfc").Device
        self.assertIn("reset_counter", mfc.NICHT_WIEDERHOLEN)
        for befehl in ("set_setpoint", "start_measuring", "measure_for_minutes", "open_valve"):
            self.assertNotIn(befehl, mfc.NICHT_WIEDERHOLEN)

    def test_microgc_messplan_wird_fortgesetzt(self):
        gc_modul = importlib.import_module("backend.drivers.inficon_microgc_fusion")
        w = gc_modul.Device.wiederaufnahme
        plan = {"method_name": "M", "prefix": "V1", "minutes": "0;10;20;30", "until_minutes": "40", "tags": "Kolbe",
                "final_run": True}
        args, kwargs = w(SimpleNamespace(), "run_schedule_named", [], plan, 15 * 60)
        self.assertEqual(kwargs["elapsed_s"], 900.0)
        self.assertEqual(kwargs["minutes"], "0;10;20;30", "Zeitpunkte bleiben - der Plan kuerzt selbst")
        self.assertIsNone(w(SimpleNamespace(), "run_schedule_named", [], {**plan, "final_run": False, "until_minutes": None}, 31 * 60))
        self.assertIsNotNone(w(SimpleNamespace(), "run_schedule_named", [], plan, 45 * 60), "Abschlussmessung steht noch aus")
        schedule = gc_modul._Schedule("V1", [], [20, 30], 5, "", until_minutes=40, final_run=True, elapsed_s=900)
        self.assertLess(abs(time.time() - schedule.t0 - 900), 2)
