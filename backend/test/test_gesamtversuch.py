# -*- test-case-name: backend.test.test_gesamtversuch -*-
"""Gesamtversuch Einkammer an Messstand II (Vorgabe 15.12.2026, docs/gesamtversuch_15-12-2026.md): Routinen
gv_gas_spuelung, gv_elektrolyse_gc und gesamtversuch_1k in config.messstand2.yml und config.messstand2.dummy.yml.
Prueft ohne Geraete:
- Reihenfolge der Schritte und dass jede Unterroutine genau ihre Parameter bekommt und VOR der Kette steht,
- jeder {Platzhalter} ist ein Parameter, jeder Parameter wird benutzt,
- die Kettenbausteine sind kettentauglich: die WT600 stoppt mit run_and_stop (nicht run_for_minutes), der
  Gashandler geht nach dem Spuelen selbst auf A, das Netzteil bekommt seine Zeit mit (schaltet selbst ab),
- die Bausteine entsprechen sonst den Einzelroutinen gas_spuelung / elektrolyse_gc.
Lauf: python -m twisted.trial backend.test.test_gesamtversuch"""
import importlib
import inspect
import re
from pathlib import Path

import yaml
from twisted.trial import unittest

ROOT = Path(__file__).resolve().parents[2]
CONFIGS = ("config.messstand2.yml", "config.messstand2.dummy.yml")
ROUTINEN = ("gv_gas_spuelung", "gv_elektrolyse_gc", "gesamtversuch_1k")
KETTE = ["ansatz_neu", "gv_gas_spuelung", "gas_messweg", "gv_elektrolyse_gc", "posthandling"]


def _config(name):
    return yaml.safe_load((ROOT / name).read_text(encoding="utf-8"))


def _platzhalter(wert):
    return re.findall(r"\{(\w+)\}", str(wert))


class GesamtversuchConfigTests(unittest.TestCase):
    def test_beide_configs_gleich(self):
        real, dummy = (_config(name)["experiments"] for name in CONFIGS)
        for name in ROUTINEN:
            self.assertEqual(real[name], dummy[name], name)

    def test_kette(self):
        for config_name in CONFIGS:
            experiments = _config(config_name)["experiments"]
            reihenfolge = list(experiments)
            routine = experiments["gesamtversuch_1k"]
            parameter = set(routine["parameters"])
            self.assertEqual([command[0] for command in routine["commands"]], KETTE)
            benutzt = set()
            for unterroutine, kwargs in routine["commands"]:
                self.assertLess(reihenfolge.index(unterroutine), reihenfolge.index("gesamtversuch_1k"),
                                f"{unterroutine} muss in der Datei vor gesamtversuch_1k stehen")
                self.assertEqual(set(kwargs), set(experiments[unterroutine]["parameters"] or {}),
                                 f"gesamtversuch_1k -> {unterroutine}: Parameter passen nicht")
                for wert in kwargs.values():
                    for platzhalter in _platzhalter(wert):
                        self.assertIn(platzhalter, parameter)
                        benutzt.add(platzhalter)
            self.assertEqual(benutzt, parameter, "jeder Parameter der Kette muss in einem Schritt ankommen")

    def test_eine_flussrate_fuer_spuelung_und_elektrolyse(self):
        schritte = dict((name, kwargs) for name, kwargs in _config(CONFIGS[0])["experiments"]["gesamtversuch_1k"]["commands"])
        for name in ("gv_gas_spuelung", "gv_elektrolyse_gc"):
            self.assertEqual(schritte[name]["rate"], "{rate}", name)
        # 17.12.2026: das Post-Handling rechnet alles aus dem Zielvolumen des Ansatzes
        self.assertEqual(schritte["posthandling"], {"zielvolumen": "{zielvolumen}"})
        self.assertEqual(len(_config(CONFIGS[0])["experiments"]["gesamtversuch_1k"]["parameters"]), 17)

    def test_microgc_misst_an_messstand_ii_immer_durchgehend(self):
        # 22.12.2026 (Vorgabe Labor): kein Feld gc_messungen mehr - der Messplan steht fest auf "0" = naechster
        # Lauf, sobald der GC wieder bereit ist, bis `minutes` um sind; danach die Abschlussmessung.
        from backend.drivers.inficon_microgc_fusion import plan_times
        for config_name in CONFIGS:
            experiments = _config(config_name)["experiments"]
            for name in ("elektrolyse_gc", "gv_elektrolyse_gc", "gesamtversuch_1k"):
                self.assertNotIn("gc_messungen", experiments[name]["parameters"], f"{config_name}: {name}")
                self.assertNotIn("gc_messungen", str(experiments[name]["commands"]), f"{config_name}: {name}")
            for name in ("elektrolyse_gc", "gv_elektrolyse_gc"):
                plan = [c[3] for c in experiments[name]["commands"] if c[:2] == ["microgc", "run_schedule_named"]]
                self.assertEqual(len(plan), 1, f"{config_name}: {name}")
                self.assertEqual((plan[0]["minutes"], plan[0]["until_minutes"], plan[0]["final_run"]),
                                 ("0", "{minutes}", True), f"{config_name}: {name}")
                self.assertEqual(plan_times(plan[0]["minutes"], 60), ([], True))      # Dauermessung

    SAEUREN = {"C2": "vol_c2", "C3": "vol_c3", "n-C4": "vol_nc4", "n-C5": "vol_nc5", "n-C6": "vol_nc6",
               "n-C7": "vol_nc7", "n-C8": "vol_nc8"}

    def test_feedback_17_12_einzelne_saeuren_und_feste_werte(self):
        for config_name in CONFIGS:
            config = _config(config_name)
            experiments = config["experiments"]
            ports = config["devices"]["pump1"]["dosing"]["ansatz_ports"]
            self.assertEqual(list(ports["carbonsaeuren"]), list(self.SAEUREN))
            self.assertNotIn("carbonsaeure", ports)
            for name in ("gesamtversuch_1k", "gesamtversuch_1k_ohne_gc", "ansatz", "ansatz_neu"):
                parameter = experiments[name]["parameters"]
                for feld in self.SAEUREN.values():
                    self.assertEqual(parameter[feld], ["float", "mL"], f"{name}: {feld}")
                for weg in ("vol_carbonsaeure", "vol_wasser", "toleranz", "pause_zugabe", "max_voltage"):
                    self.assertNotIn(weg, parameter, f"{name}: {weg}")
            for name in ("ansatz", "ansatz_neu"):
                (befehl,) = [c for c in experiments[name]["commands"] if c[1] == "prepare_solution"]
                kwargs = befehl[3]
                self.assertEqual(kwargs["saeuren"], ";".join(f"{n}={{{p}}}" for n, p in self.SAEUREN.items()))
                self.assertEqual((kwargs["tolerance"], kwargs["pause_s"], kwargs["min_fill_fraction"]), (0.3, 1, 0.6))
                self.assertNotIn("vol_wasser", kwargs)
                self.assertNotIn("vol_carbonsaeure", kwargs)
            (ph,) = [c for c in experiments["ph_regelung"]["commands"] if c[1] == "regulate_ph"]
            self.assertEqual(ph[3]["tolerance"], 0.3)
            self.assertNotIn("toleranz", experiments["ph_regelung"]["parameters"])
            for name in ("elektrolyse", "elektrolyse_gc", "gv_elektrolyse", "gv_elektrolyse_gc"):
                (psu,) = [c for c in experiments[name]["commands"] if c[1] == "output_constant_current"]
                self.assertEqual(psu[3]["max_voltage"], 48, name)
                self.assertNotIn("max_voltage", experiments[name]["parameters"], name)
            self.assertEqual(len(experiments["vorfuellen"]["parameters"]), 14)      # Wasser, 12 Ports, Menge je Port

    def test_regelparameter_der_ph_regelung_sind_fest(self):
        # 17.12.2026: Wartezeit 15 s, grosse Dosis 5 % und kleine Dosis 1 % von vol_naoh / 1,04 - keine Felder mehr
        from backend.experiments.experimentfactory import rechnen
        for config_name in CONFIGS:
            experiments = _config(config_name)["experiments"]
            for name in ("ansatz", "ansatz_neu", "gesamtversuch_1k", "gesamtversuch_1k_ohne_gc"):
                for feld in ("vol_gross", "vol_klein", "wartezeit_ph_messung"):
                    self.assertNotIn(feld, experiments[name]["parameters"], name)
            for name in ("ansatz", "ansatz_neu"):
                (befehl,) = [c for c in experiments[name]["commands"] if c[1] == "prepare_solution"]
                kwargs = befehl[3]
                self.assertEqual(kwargs["wait_s"], 15)
                self.assertEqual(rechnen(kwargs["vol_gross"][1:].format(vol_naoh=10)), 0.4808)
                self.assertEqual(rechnen(kwargs["vol_klein"][1:].format(vol_naoh=10)), 0.0962)
            self.assertIn("vol_gross", experiments["ph_regelung"]["parameters"])

    def test_bausteine_sind_kettentauglich(self):
        config = _config(CONFIGS[0])
        experiments, devices = config["experiments"], config["devices"]
        for name in ("gv_gas_spuelung", "gv_elektrolyse_gc"):
            commands = experiments[name]["commands"]
            for device, method, args, kwargs in commands:
                driver = importlib.import_module(f"backend.drivers.{devices[device]['driver']}").Device
                self.assertTrue(callable(getattr(driver, method, None)), f"{name}: {device}.{method}")
                for wert in list(args) + list(kwargs.values()):
                    for platzhalter in _platzhalter(wert):
                        self.assertIn(platzhalter, experiments[name]["parameters"])
            pumpe = [c for c in commands if c[0] == "anolyte_pump"]
            self.assertEqual([c[1] for c in pumpe], ["run_and_stop"],
                             f"{name}: in einer Kette muss der Pumpenstopp ein normaler Befehl sein")
        spuelung = experiments["gv_gas_spuelung"]["commands"]
        self.assertEqual(spuelung[:2], [["gashandler", "hold_position", [], {"position": "B", "minutes": "{minutes}"}],
                                        ["gashandler", "set_position", [], {"position": "A"}]])
        netzteil = [c for c in experiments["gv_elektrolyse_gc"]["commands"] if c[0] == "psu1"]
        self.assertEqual(len(netzteil), 1)
        self.assertEqual(netzteil[0][1], "output_constant_current")
        self.assertEqual(netzteil[0][3]["minutes"], "{minutes}", "ohne Zeit bliebe das Netzteil nach der Elektrolyse an")

    def test_netzteiltreiber_schalten_mit_zeit_selbst_ab(self):
        for config_name in CONFIGS:
            driver = _config(config_name)["devices"]["psu1"]["driver"]
            methode = importlib.import_module(f"backend.drivers.{driver}").Device.output_constant_current
            self.assertIn("minutes", inspect.signature(methode).parameters, driver)
            quelle = inspect.getsource(methode)
            self.assertIn("stop_current", quelle, driver)

    def test_bausteine_entsprechen_den_einzelroutinen(self):
        experiments = _config(CONFIGS[0])["experiments"]

        def ohne_pumpe_und_ruecksteller(commands):
            return [c for c in commands if c[0] != "anolyte_pump" and c != ["gashandler", "set_position", [], {"position": "A"}]]
        for baustein, original in (("gv_gas_spuelung", "gas_spuelung"), ("gv_elektrolyse_gc", "elektrolyse_gc")):
            self.assertEqual(experiments[baustein]["parameters"], experiments[original]["parameters"])
            self.assertEqual(experiments[baustein]["observables"], experiments[original]["observables"])
            self.assertEqual(ohne_pumpe_und_ruecksteller(experiments[baustein]["commands"]),
                             ohne_pumpe_und_ruecksteller(experiments[original]["commands"]))


class GesamtversuchOhneGcTests(unittest.TestCase):
    """17.12.2026: gesamtversuch_1k_ohne_gc - dieselbe Kette ohne microGC (ein GC fuer zwei Messstaende)."""
    KETTE = ["ansatz_neu", "gv_gas_spuelung", "gas_messweg", "gv_elektrolyse", "posthandling"]

    def test_beide_configs_gleich(self):
        real, dummy = (_config(name)["experiments"] for name in CONFIGS)
        for name in ("gv_elektrolyse", "gesamtversuch_1k_ohne_gc"):
            self.assertEqual(real[name], dummy[name], name)

    def test_kette_und_parameter(self):
        for config_name in CONFIGS:
            experiments = _config(config_name)["experiments"]
            reihenfolge = list(experiments)
            routine = experiments["gesamtversuch_1k_ohne_gc"]
            parameter = set(routine["parameters"])
            self.assertEqual([command[0] for command in routine["commands"]], self.KETTE)
            benutzt = set()
            for unterroutine, kwargs in routine["commands"]:
                self.assertLess(reihenfolge.index(unterroutine), reihenfolge.index("gesamtversuch_1k_ohne_gc"))
                self.assertEqual(set(kwargs), set(experiments[unterroutine]["parameters"] or {}), unterroutine)
                for wert in kwargs.values():
                    benutzt.update(_platzhalter(wert))
            self.assertEqual(benutzt, parameter)
            mit_gc = experiments["gesamtversuch_1k"]["parameters"]
            self.assertEqual(list(routine["parameters"].items()),
                             [(k, v) for k, v in mit_gc.items() if k not in ("versuch", "gc_messungen")])

    def _geraete(self, experiments, name):
        geraete = set()
        for command in experiments[name]["commands"]:
            if len(command) == 2:
                geraete |= self._geraete(experiments, command[0])
            else:
                geraete.add(command[0])
        for observable in experiments[name].get("observables") or []:
            geraete.add(observable[0])
        return geraete

    def test_microgc_wird_nirgends_benutzt(self):
        for config_name in CONFIGS:
            experiments = _config(config_name)["experiments"]
            self.assertNotIn("microgc", self._geraete(experiments, "gesamtversuch_1k_ohne_gc"))
            self.assertIn("microgc", self._geraete(experiments, "gesamtversuch_1k"))

    def test_baustein_ist_gv_elektrolyse_gc_ohne_gc(self):
        experiments = _config(CONFIGS[0])["experiments"]
        mit, ohne = experiments["gv_elektrolyse_gc"], experiments["gv_elektrolyse"]
        self.assertEqual(ohne["commands"], [c for c in mit["commands"] if c[0] != "microgc"])
        self.assertEqual(ohne["observables"], [o for o in mit["observables"] if o[0] != "microgc"])
        self.assertEqual(ohne["parameters"], {k: v for k, v in mit["parameters"].items() if k not in ("versuch", "gc_messungen")})
