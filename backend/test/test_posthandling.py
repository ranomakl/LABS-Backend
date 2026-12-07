# -*- test-case-name: backend.test.test_posthandling -*-
"""Post-Handling an Messstand II (docs/fragen_posthandling_07-12-2026.txt): Routinen post_umpumpen, post_ventil,
post_reaktor_leeren, post_n2_spuelung und posthandling in config.messstand2.yml und config.messstand2.dummy.yml.
Prueft ohne Geraete:
- jeder Geraetebefehl zeigt auf ein Geraet der Config und eine Methode des Treibers,
- jede Unterroutine steht VOR der aufrufenden Routine und bekommt genau ihre Parameter (die Factory verlangt das),
- jeder {Platzhalter} ist ein Parameter der Routine,
- die Reihenfolge der Vorgabe: drei Entleerungen in den Phasentrenner, die vierte in den Waste, dann Stickstoff,
- Bausteine schalten selbst wieder ab (Unterroutinen stellen die Geraete am Ende NICHT in den sicheren Zustand).
Lauf: python -m twisted.trial backend.test.test_posthandling"""
import importlib
import re
from pathlib import Path

import yaml
from twisted.trial import unittest

ROOT = Path(__file__).resolve().parents[2]
CONFIGS = ("config.messstand2.yml", "config.messstand2.dummy.yml")
BAUSTEINE = ("post_umpumpen", "post_ventil", "post_reaktor_leeren", "post_n2_spuelung")
ROUTINEN = BAUSTEINE + ("posthandling",)


def _config(name):
    return yaml.safe_load((ROOT / name).read_text(encoding="utf-8"))


def _platzhalter(wert):
    return re.findall(r"\{(\w+)\}", str(wert))


class PosthandlingConfigTests(unittest.TestCase):
    def _pruefe(self, config):
        devices, experiments = config["devices"], config["experiments"]
        reihenfolge = list(experiments)
        for name in ROUTINEN:
            self.assertIn(name, experiments)
            routine = experiments[name]
            parameter = set((routine.get("parameters") or {}).keys())
            for command in routine["commands"]:
                if len(command) == 4:
                    device, method, args, kwargs = command
                    self.assertIn(device, devices, f"{name}: Geraet {device} fehlt")
                    driver = importlib.import_module(f"backend.drivers.{devices[device]['driver']}")
                    self.assertTrue(callable(getattr(driver.Device, method, None)),
                                    f"{name}: {device}.{method} gibt es im Treiber nicht")
                    werte = list(args) + list(kwargs.values())
                else:
                    unterroutine, kwargs = command
                    self.assertIn(unterroutine, experiments, f"{name}: Unterroutine {unterroutine} fehlt")
                    self.assertLess(reihenfolge.index(unterroutine), reihenfolge.index(name),
                                    f"{unterroutine} muss in der Datei vor {name} stehen")
                    erwartet = set((experiments[unterroutine].get("parameters") or {}).keys())
                    self.assertEqual(set(kwargs), erwartet, f"{name} -> {unterroutine}: Parameter passen nicht")
                    werte = list(kwargs.values())
                for wert in werte:
                    for platzhalter in _platzhalter(wert):
                        self.assertIn(platzhalter, parameter, f"{name}: Platzhalter {platzhalter} ohne Parameter")
            for device, _observable, _typ, _einheit in routine["observables"] or []:
                self.assertIn(device, devices, f"{name}: Observable-Geraet {device} fehlt")

    def test_beide_configs(self):
        real, dummy = (_config(name) for name in CONFIGS)
        self._pruefe(real)
        self._pruefe(dummy)
        for name in ROUTINEN:
            self.assertEqual(real["experiments"][name], dummy["experiments"][name], name)

    def test_ablauf_der_vorgabe(self):
        routine = _config("config.messstand2.yml")["experiments"]["posthandling"]
        self.assertEqual(list(routine["parameters"]), [
            "rate", "vol_cyclohexan", "vol_wasser_1", "vol_wasser_2",
            "leeren_start", "leeren_cyclohexan", "leeren_wasser_1", "leeren_wasser_2", "n2_minuten"])
        rueck = ["post_umpumpen", {"rate": "-{rate}", "minutes": 1}]     # Drehrichtung umgekehrt, 1 min
        vor = ["post_umpumpen", {"rate": "{rate}", "minutes": 2}]        # umwaelzen, 2 min
        self.assertEqual(routine["commands"], [
            rueck,                                                               # 1
            ["post_ventil", {"position": "B"}],                                  # 2 Phasentrenner
            ["post_reaktor_leeren", {"minutes": "{leeren_start}"}],
            ["zugabe", {"port": 16, "volume": "{vol_cyclohexan}"}],              # 3 Cyclohexan an Port 16
            vor, rueck,                                                          # 4
            ["post_reaktor_leeren", {"minutes": "{leeren_cyclohexan}"}],         # 5
            ["spuelen", {"volume": "{vol_wasser_1}"}], vor, rueck,               # 6
            ["post_reaktor_leeren", {"minutes": "{leeren_wasser_1}"}],           # 7
            ["spuelen", {"volume": "{vol_wasser_2}"}], vor, rueck,               # 8
            ["post_ventil", {"position": "A"}],                                  # 9 Waste
            ["post_reaktor_leeren", {"minutes": "{leeren_wasser_2}"}],
            ["post_n2_spuelung", {"gasrate": 20, "minutes": "{n2_minuten}"}],    # 12 (mfc2 = Bronkhorst "3", 20 mL/min)
        ])

    def test_nur_das_zweite_waschwasser_geht_in_den_waste(self):
        commands = _config("config.messstand2.yml")["experiments"]["posthandling"]["commands"]
        ventil, ziele = "A", []                       # A = Waste = Ruhezustand
        for name, kwargs in commands:
            if name == "post_ventil":
                ventil = kwargs["position"]
            elif name == "post_reaktor_leeren":
                ziele.append(ventil)
        self.assertEqual(ziele, ["B", "B", "B", "A"])

    def test_bausteine_schalten_selbst_ab(self):
        experiments = _config("config.messstand2.yml")["experiments"]
        self.assertEqual(experiments["post_reaktor_leeren"]["commands"], [
            ["lowflow_pumpe", "hold_position", [], {"position": "B", "minutes": "{minutes}"}],
            ["lowflow_pumpe", "set_position", [], {"position": "A"}],
        ])
        n2 = experiments["post_n2_spuelung"]["commands"]
        self.assertEqual(n2[:2], [
            ["gashandler", "hold_position", [], {"position": "B", "minutes": "{minutes}"}],
            ["gashandler", "set_position", [], {"position": "A"}],
        ])
        self.assertNotIn("anolyte_pump", [c[0] for c in n2])     # Stickstoff ohne Pumpe
        self.assertNotIn("microgc", [c[0] for c in n2])          # und ohne GC
        # Cyclohexan haengt an Port 16 (07.12.2026); die Ports 1-7 sind belegt (dosing: bei pump1)
        dosing = _config("config.messstand2.yml")["devices"]["pump1"]["dosing"]
        belegt = {dosing["water_port"], *dosing["ph_ports"].values(), *dosing["ansatz_ports"].values()}
        self.assertNotIn(16, belegt)
