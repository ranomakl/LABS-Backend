# -*- test-case-name: backend.test.test_bronkhorst_messbereich -*-
"""Bronkhorst: der Messbereich kommt aus dem Geraet, nicht aus der Config (22.12.2026).

Anlass: die Bronkhorst (20 und 50 mln/min) werden zwischen den Messstaenden getauscht, die FTDI-Adapter bleiben
am Pi. Mit dem falschen max_flow_ml_min in der Config stimmten Anzeige und Sollwert nicht. Der Treiber liest
darum beim Verbinden Capacity100% (Prozess 1, Parameter 13) und Capacity unit (Prozess 1, Parameter 31).
Prueft ohne Geraet:
- die Lese-Frames sind byte-gleich mit denen aus tools/lese_mfc.py (an beiden Geraeten bestaetigt),
- die am Geraet beobachteten Antworten werden gelesen: 50 "mln/min" -> 50 mL/min, 20000 "uln/min" -> 20 mL/min,
- der Wert des Geraets schlaegt den der Config (Geraet getauscht), Anzeige und Sollwert rechnen damit,
- unbekannte Einheit oder unsinniger Wert: kein stiller Ersatz - der alte Wert bleibt, ohne Wert kein Sollwert,
- initial_commands liest den Messbereich nach dem Oeffnen des Ventils und vor dem Setpoint-Ruecklesen,
- in keiner Config steht noch ein max_flow_ml_min bei einem Bronkhorst.
Lauf: python -m twisted.trial backend.test.test_bronkhorst_messbereich"""
import struct
from pathlib import Path

import yaml
from twisted.trial import unittest

from backend.drivers import bronkhorst_mfc as modul

ROOT = Path(__file__).resolve().parents[2]
CONFIGS = ("config.yml", "config.dummy.yml", "config.messstand2.yml", "config.messstand2.dummy.yml")


def _float_hex(wert: float) -> str:
    return struct.pack(">f", wert).hex().upper()


def _text_hex(text: str) -> str:
    return "00" + text.encode("ascii").hex().upper() + "00"     # Laengenbyte, Zeichen, Nullzeichen


def _geraet(**kwargs):
    return modul.Device("127.0.0.1:9", node="03", **kwargs)     # wird nie verbunden


class _Sammler:
    """Faengt ab, was der Treiber als Observables an den Unterbau weiterreicht."""

    def __enter__(self):
        self.werte = {}
        self._original = modul.SinglechannelBaseDevice.update_observables
        sammler = self

        def update(geraet, observables, *args, **kwargs):
            sammler.werte.update(observables)
        modul.SinglechannelBaseDevice.update_observables = update
        return self

    def __exit__(self, *exc):
        modul.SinglechannelBaseDevice.update_observables = self._original


def _melde(dev, capacity, unit):
    with _Sammler() as s:
        dev.update_observables({"capacity_raw": _float_hex(capacity)})
        dev.update_observables({"capacity_unit_raw": _text_hex(unit)})
    return s.werte


class FrameTests(unittest.TestCase):
    def test_lese_frames_wie_in_lese_mfc(self):
        dev = _geraet()
        self.assertEqual(dev.get_cmd("READ_CAPACITY", query=True).parameters.commandstring, ":06030401410" "14D")
        self.assertEqual(dev.get_cmd("READ_CAPACITY_UNIT", query=True).parameters.commandstring, ":070304016101" "7F00")

    def test_antworten_des_geraets_passen_auf_die_muster(self):
        dev = _geraet()
        zahl = dev.get_cmd("READ_CAPACITY", query=True).parser.pattern
        text = dev.get_cmd("READ_CAPACITY_UNIT", query=True).parser.pattern
        m = zahl.match(":0803020141" + _float_hex(50.0))
        self.assertEqual(modul._hex_to_float32(m.group("capacity_raw")), 50.0)
        # am Geraet beobachtet (tools/lese_mfc.py, Kommentar in decode)
        m = text.match(":0D03020161006D6C6E2F6D696E00")
        self.assertEqual(modul._hex_to_string(m.group("capacity_unit_raw")), "mln/min")
        self.assertEqual(modul._hex_to_string(_text_hex("ln/min ")), "ln/min")       # aufgefuellt mit Leerzeichen


class MessbereichTests(unittest.TestCase):
    def test_50er_und_20er(self):
        dev = _geraet()
        self.assertIsNone(dev.max_flow_ml_min)                       # kein Vorgabewert mehr
        self.assertEqual(_melde(dev, 50.0, "mln/min"), {"max_flow": 50.0})
        self.assertEqual(dev.max_flow_ml_min, 50.0)
        self.assertEqual(_melde(dev, 20000.0, "uln/min"), {"max_flow": 20.0})     # so meldet sich der 20er
        self.assertEqual(dev.max_flow_ml_min, 20.0)

    def test_erst_wenn_beide_teile_da_sind(self):
        dev = _geraet()
        with _Sammler() as s:
            dev.update_observables({"capacity_raw": _float_hex(50.0)})
        self.assertEqual((s.werte, dev.max_flow_ml_min), ({}, None))
        with _Sammler() as s:
            dev.update_observables({"capacity_unit_raw": _text_hex("mln/min")})
        self.assertEqual((s.werte, dev.max_flow_ml_min), ({"max_flow": 50.0}, 50.0))

    def test_geraet_schlaegt_config_nach_einem_tausch(self):
        dev = _geraet(max_flow_ml_min=20.0)                          # alte Config-Zeile, jetzt haengt der 50er dran
        self.assertEqual(dev.max_flow_ml_min, 20.0)                  # gilt nur, bis das Geraet geantwortet hat
        _melde(dev, 50.0, "mln/min")
        self.assertEqual(dev.max_flow_ml_min, 50.0)
        with _Sammler() as s:
            dev.update_observables({"measure_raw": f"{32000:04X}"})
            dev.update_observables({"setpoint_raw": f"{16000:04X}"})
        self.assertEqual(s.werte, {"flow": 50.0, "setpoint": 25.0})
        self.assertEqual(dev._ml_min_to_raw("20"), 12800)            # 20 mL/min = 40 % von 50, nicht mehr 100 %
        self.assertEqual(dev._ml_min_to_raw(80), 32000)              # ueber dem Messbereich: begrenzt

    def test_unbekannte_einheit_oder_unsinniger_wert_ersetzt_nichts(self):
        for capacity, unit in ((50.0, "mls/min"), (50.0, "g/h"), (0.0, "mln/min"), (float("nan"), "mln/min"),
                               (-5.0, "mln/min")):
            dev = _geraet(max_flow_ml_min=20.0)
            self.assertEqual(_melde(dev, capacity, unit), {}, (capacity, unit))
            self.assertEqual(dev.max_flow_ml_min, 20.0, (capacity, unit))
            ohne = _geraet()
            _melde(ohne, capacity, unit)
            self.assertIsNone(ohne.max_flow_ml_min, (capacity, unit))

    def test_ohne_messbereich_kein_sollwert_und_keine_anzeige(self):
        dev = _geraet()
        self.assertRaises(ValueError, dev._ml_min_to_raw, 20)
        with _Sammler() as s:
            dev.update_observables({"measure_raw": f"{16000:04X}"})
            dev.update_observables({"setpoint_raw": f"{16000:04X}"})
            dev.update_observables({"counter_raw": _float_hex(12.5)})
        self.assertEqual(s.werte, {"counter": 12.5})                 # der Zaehler braucht den Messbereich nicht

    def test_alle_einheiten_der_tabelle(self):
        for unit, erwartet in (("uln/min", 0.05), ("mln/min", 50.0), ("ln/min", 50000.0), ("MLN/MIN", 50.0)):
            dev = _geraet()
            _melde(dev, 50.0, unit)
            self.assertAlmostEqual(dev.max_flow_ml_min, erwartet, places=6, msg=unit)
        dev = _geraet()
        _melde(dev, 3.0, "ln/h")
        self.assertAlmostEqual(dev.max_flow_ml_min, 50.0, places=4)


class AblaufTests(unittest.TestCase):
    def test_initial_commands_lesen_den_messbereich_vor_dem_setpoint(self):
        dev = _geraet()
        folge = []
        dev.write = lambda name, **kwargs: folge.append(name)
        dev.query = lambda name, **kwargs: folge.append(name)
        dev.initial_commands()
        self.assertEqual(folge, ["SET_SETPOINT", "READ_CAPACITY", "READ_CAPACITY_UNIT", "READ_SETPOINT"])

    def test_keine_config_nennt_noch_einen_messbereich(self):
        for name in CONFIGS:
            devices = yaml.safe_load((ROOT / name).read_text(encoding="utf-8"))["devices"]
            mfcs = {k: v for k, v in devices.items() if v.get("driver") == "bronkhorst_mfc"}
            self.assertTrue(mfcs, name)
            for geraet, eintrag in mfcs.items():
                self.assertNotIn("max_flow_ml_min", eintrag, f"{name}: {geraet}")
