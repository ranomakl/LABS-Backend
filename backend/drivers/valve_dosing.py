# -*- test-case-name: backend.test.test_valve_dosing -*-
"""Zugabe ueber ein Auswahlventil (Messstand II, 06.11.2026): Vorratsgefaesse an den Ports eines
Mehrwegeventils, EINE Pumpe zwischen Ventil und Reaktor.

Aufbau:
    Port 1 Wasser, Port 2..n Reagenzien -> Ventil -> Schlauch (Totvolumen) -> Pumpe -> Reaktor

Eine Zugabe aus Port P ist immer:
    1. Pumpe steht, Ventil auf P, Position zuruecklesen
    2. Pumpe foerdert das Volumen V            (vorne laeuft dabei Wasser aus dem Schlauch in den Reaktor)
    3. Pumpe steht, Ventil auf den Wasser-Port
    4. Pumpe foerdert die Spuelmenge           (schiebt das Reagenz in den Reaktor, Schlauch wieder Wasser)
In den Reaktor gelangen also V + Spuelmenge; davon V Reagenz. Die Spuelmenge ist
flush_factor * dead_volume_ml. Aus dem Wasser-Port selbst wird ohne Spuelschritt gefoerdert.

Warum ein MixIn im Pumpentreiber und kein eigenes Geraet: Jedes Geraet im Backend braucht eine
Verbindung, und ein Experiment schickt seine Befehle an alle Geraete gleichzeitig los - die Reihenfolge
"erst Ventil, dann Pumpe, dann wieder Ventil" laesst sich in config.yml nicht ausdruecken. Vorbild ist
der microGC, der die Ventile seiner Gasstroeme selbst stellt (link_devices, inficon_microgc_fusion.py):
die Pumpe bleibt fuer die ganze Zugabe Busy und stellt das Ventil selbst. Der Kern (Setup, Experiment)
bleibt unveraendert.

Der Wirts-Treiber (z.B. longer_bt100_1f.Device) muss liefern:
    _dosing_pump_start(rate_ml_min, clockwise=True) -> Befehl (.deferred_result feuert bei der Bestaetigung, .time ist der
                                       Zeitpunkt des Sendens); muss auch im Busy-Zustand rausgehen
    _dosing_pump_stop()             -> Befehl, ebenso
und in __init__ self._init_dosing(dosing) aufrufen (dosing = Abschnitt `dosing:` des Geraets in der
Konfiguration, None = Funktion nicht eingerichtet).

Zeitsteuerung: Die Laufzeit zaehlt vom SENDEN des Startbefehls bis zum SENDEN des Stoppbefehls. Beide
Frames sind gleich lang, die Uebertragungszeit (bei 1200 Baud ~90 ms) hebt sich damit auf. Waehrend
einer Zugabe wird die Pumpe NICHT periodisch abgefragt, damit der Stopp nie hinter einer Abfrage wartet.

Rezept (10.11.2026): add_recipe faehrt mehrere Zugaben nacheinander ab (Leitsalz, Wasser, Saeuren, NaOH, ...)
und fuellt am Ende mit Wasser auf ein Zielvolumen auf. Die Volumina werden direkt eingegeben (mL); die
Umrechnung aus Konzentrationen (Blatt 2 der Exceltabelle) ist noch offen und kommt davor, nicht hierher.
Vor dem ersten Ventilschritt wird das Volumenbudget geprueft: passt Rezept + Spuelwasser nicht ins
Zielvolumen, laeuft nichts an und der Lauf endet als Failed.

pH-Regelung (11.11.2026, fachliche Vorgabe): vier Flaschen an festen Ventil-Ports (dosing: ph_ports -
Base stark/schwach, Saeure stark/schwach), vier Schritte in fester Reihenfolge stark/gross -> stark/klein ->
schwach/gross -> schwach/klein. Richtung nach dem aktuellen pH (unter dem Ziel Base, ueber dem Ziel Saeure);
gleiche Seite wie vor der letzten Dose = Schritt bleibt, Seite gewechselt = naechster Schritt, nie zurueck.
Im letzten Schritt (schwach/klein) wird bei jedem weiteren Seitenwechsel die Dose halbiert (24.11.2026),
statt mit vol_klein hin und her zu pendeln - bis der pH im Zielfenster liegt. Aendert sich der pH nach der
jeweils ersten Dose aus einer STARKEN Flasche um weniger als 0,1, kommt einmalig die dreifache Dose
(24.11.2026; je starke Flasche hoechstens einmal).
Jede Dose mit Spuelen, dann Wartezeit, dann wieder messen, bis der pH im Zielfenster liegt; danach mit Wasser
auf das Zielvolumen auffuellen - in fuenf Portionen (je 20 % der Auffuellmenge; bis 16.12.2026 zehn), nach jeder Portion Wartezeit und
pH-Messung; liegt der pH nicht mehr im Fenster, regelt die Schleife mit ihrem aktuellen Zustand (Schritt, halbierte
Dose) nach, dann die naechste Portion (25.11.2026: beim Lauf vom 25.11. zog das Fuellwasser den pH von 9,8
auf 7,7, ohne dass es jemand gemessen haette). regulate_ph = nur Regelung + Auffuellen (Routine ph_regelung); add_recipe_ph =
feste Zugaben + Regelung + Auffuellen (Routine ansatz). Abbruch (Failed): kein oder veralteter pH-Wert,
Status nicht Good, Zielvolumen voll, Notbremse nach 40 Dosen. Die Schrittliste
waechst dabei dynamisch (Step 'ph' haengt die naechsten Schritte an).
"""

import time

from twisted.internet import defer

from backend.conditions.conditions import ObservableEqualsValueCondition
from backend.devices import devicestate

DOSING_OBSERVABLE = "dosing"          # "running" / "finished" / "failed" / "cancelled"

# Pflichtangaben unter `dosing:` - bewusst OHNE Default (Kalibrier- und Aufbauwerte: ein plausibler
# Fehlwert wuerde still falsche Konzentrationen ansetzen; ein Startabbruch ist billiger).
REQUIRED_KEYS = ("valve", "water_port", "dead_volume_ml", "flush_factor",
                 "min_rate_ml_min", "max_rate_ml_min", "min_dose_seconds")
PH_PORT_KEYS = ("base_stark", "base_schwach", "saeure_stark", "saeure_schwach")
ANSATZ_PORT_KEYS = ("leitsalz", "carbonsaeure")
OPTIONAL_KEYS = {"valve_timeout_s": 20.0,    # so lange darf das Ventil brauchen, bis es die Position meldet
                 "settle_s": 0.5,            # Pause zwischen Ventil-Bestaetigung und Pumpenstart
                 "ph_device": None,          # Geraet, das den pH liefert (pH-Regelung), z.B. liquiline
                 "ph_observable": "ph_value",  # dessen Observable mit dem pH; Status = gleicher Name mit _status
                 "ph_max_age_s": 15.0,       # aelter darf der letzte pH-Wert nicht sein (Messgeraet liefert?)
                 "ph_ports": None,           # Flaschen der pH-Regelung: {base_stark: p, base_schwach: p,
                                             #   saeure_stark: p, saeure_schwach: p}; 0/fehlt = nicht vorhanden
                 "ansatz_ports": None,       # feste Zugaben des Ansatzes: {leitsalz: p, carbonsaeure: p,
                                             #   carbonsaeuren: {Name: p, ...}} (einzelne Saeuren, 17.12.2026)
                 "clockwise": True}          # Drehrichtung der Dosierpumpe bei JEDER Zugabe ueber das Ventil
                                             #   (19.11.2026: Messstand II nach links = false)


class DosingSettings:
    """Geprueft eingelesener Abschnitt `dosing:` eines Pumpengeraets."""

    def __init__(self, config: dict):
        if not isinstance(config, dict):
            raise ValueError(f"dosing: muss ein Abschnitt mit Schluesseln sein, nicht {config!r}")
        missing = [key for key in REQUIRED_KEYS if key not in config]
        if missing:
            raise ValueError(f"dosing: Pflichtangaben fehlen: {missing} (kein Default - Aufbau-/Kalibrierwerte)")
        unknown = [key for key in config if key not in REQUIRED_KEYS and key not in OPTIONAL_KEYS]
        if unknown:
            raise ValueError(f"dosing: unbekannte Schluessel {unknown}; erlaubt sind "
                             f"{list(REQUIRED_KEYS) + list(OPTIONAL_KEYS)}")
        self.valve = str(config["valve"])
        self.water_port = int(config["water_port"])
        self.dead_volume_ml = float(config["dead_volume_ml"])
        self.flush_factor = float(config["flush_factor"])
        self.min_rate_ml_min = float(config["min_rate_ml_min"])
        self.max_rate_ml_min = float(config["max_rate_ml_min"])
        self.min_dose_seconds = float(config["min_dose_seconds"])
        self.valve_timeout_s = float(config.get("valve_timeout_s", OPTIONAL_KEYS["valve_timeout_s"]))
        self.settle_s = float(config.get("settle_s", OPTIONAL_KEYS["settle_s"]))
        self.ph_device = config.get("ph_device")
        self.ph_device = None if self.ph_device in (None, "") else str(self.ph_device)
        self.ph_observable = str(config.get("ph_observable", OPTIONAL_KEYS["ph_observable"]))
        self.ph_max_age_s = float(config.get("ph_max_age_s", OPTIONAL_KEYS["ph_max_age_s"]))
        if self.ph_max_age_s <= 0:
            raise ValueError("dosing: ph_max_age_s muss > 0 sein")
        self.clockwise = config.get("clockwise", OPTIONAL_KEYS["clockwise"])
        if not isinstance(self.clockwise, bool):
            raise ValueError(f"dosing: clockwise muss true oder false sein, nicht {self.clockwise!r}")
        self.ph_ports = None
        ports = config.get("ph_ports")
        if ports is not None:
            if not isinstance(ports, dict):
                raise ValueError(f"dosing: ph_ports muss ein Abschnitt mit base_stark/base_schwach/saeure_stark/"
                                 f"saeure_schwach sein, nicht {ports!r}")
            unknown = [k for k in ports if k not in PH_PORT_KEYS]
            if unknown:
                raise ValueError(f"dosing: ph_ports: unbekannte Schluessel {unknown}; erlaubt sind {list(PH_PORT_KEYS)}")
            self.ph_ports = {}
            for key in PH_PORT_KEYS:
                value = _number_or_zero(ports.get(key))
                if value != int(value) or value < 0:
                    raise ValueError(f"dosing: ph_ports: {key} = {ports.get(key)!r} ist keine ganze Zahl >= 0")
                if int(value) == self.water_port:
                    raise ValueError(f"dosing: ph_ports: {key} = {int(value)} ist der Wasser-Port")
                self.ph_ports[key] = int(value)
            used = [v for v in self.ph_ports.values() if v]
            if len(used) != len(set(used)):
                raise ValueError(f"dosing: ph_ports: ein Port ist doppelt vergeben: {self.ph_ports}")
        self.ansatz_ports = None
        self.carbonsaeuren = {}
        ports = config.get("ansatz_ports")
        if ports is not None:
            if not isinstance(ports, dict):
                raise ValueError(f"dosing: ansatz_ports muss ein Abschnitt mit leitsalz/carbonsaeure sein, nicht {ports!r}")
            unknown = [k for k in ports if k not in ANSATZ_PORT_KEYS and k != "carbonsaeuren"]
            if unknown:
                raise ValueError(f"dosing: ansatz_ports: unbekannte Schluessel {unknown}; erlaubt sind "
                                 f"{list(ANSATZ_PORT_KEYS) + ['carbonsaeuren']}")
            self.ansatz_ports = {}
            for key in ANSATZ_PORT_KEYS:
                value = _number_or_zero(ports.get(key))
                if value != int(value) or value < 0:
                    raise ValueError(f"dosing: ansatz_ports: {key} = {ports.get(key)!r} ist keine ganze Zahl >= 0")
                if int(value) == self.water_port:
                    raise ValueError(f"dosing: ansatz_ports: {key} = {int(value)} ist der Wasser-Port")
                self.ansatz_ports[key] = int(value)
            # 17.12.2026: einzelne Carbonsaeuren an eigenen Ports - {Name wie im Versuchsplan (z.B. n-C6): Port}.
            # 0 = Flasche nicht angesteckt. Zugegeben wird in der Reihenfolge der Ports.
            saeuren = ports.get("carbonsaeuren")
            if saeuren is not None:
                if not isinstance(saeuren, dict):
                    raise ValueError(f"dosing: ansatz_ports: carbonsaeuren muss ein Abschnitt Name: Port sein, "
                                     f"nicht {saeuren!r}")
                for name, port in saeuren.items():
                    value = _number_or_zero(port)
                    if value != int(value) or value < 0:
                        raise ValueError(f"dosing: ansatz_ports: carbonsaeuren: {name} = {port!r} ist keine ganze Zahl >= 0")
                    if int(value) == self.water_port:
                        raise ValueError(f"dosing: ansatz_ports: carbonsaeuren: {name} = {int(value)} ist der Wasser-Port")
                    self.carbonsaeuren[str(name).strip()] = int(value)
            used = ([v for v in self.ansatz_ports.values() if v] + [v for v in self.carbonsaeuren.values() if v]
                    + [v for v in (self.ph_ports or {}).values() if v])
            if self.carbonsaeuren and len(used) != len(set(used)):
                raise ValueError(f"dosing: ein Port ist doppelt vergeben (ph_ports {self.ph_ports}, ansatz_ports "
                                 f"{self.ansatz_ports}, carbonsaeuren {self.carbonsaeuren})")
        if self.water_port < 1:
            raise ValueError(f"dosing: water_port {self.water_port} muss >= 1 sein")
        if self.dead_volume_ml <= 0:
            raise ValueError(f"dosing: dead_volume_ml {self.dead_volume_ml} muss > 0 sein")
        if self.flush_factor < 1:
            raise ValueError(f"dosing: flush_factor {self.flush_factor} muss >= 1 sein "
                             f"(sonst bleibt Reagenz im Schlauch)")
        if not 0 < self.min_rate_ml_min <= self.max_rate_ml_min:
            raise ValueError(f"dosing: 0 < min_rate_ml_min ({self.min_rate_ml_min}) <= max_rate_ml_min "
                             f"({self.max_rate_ml_min}) verletzt")
        if self.min_dose_seconds <= 0:
            raise ValueError(f"dosing: min_dose_seconds {self.min_dose_seconds} muss > 0 sein")
        if self.valve_timeout_s <= 0 or self.settle_s < 0:
            raise ValueError("dosing: valve_timeout_s muss > 0 und settle_s >= 0 sein")

    @property
    def flush_volume_ml(self) -> float:
        return self.dead_volume_ml * self.flush_factor


def choose_rate(volume_ml: float, settings: DosingSettings, rate=None) -> float:
    """Flussrate (mL/min) fuer ein Volumen. Ohne Vorgabe so, dass die Pumpe mindestens
    min_dose_seconds laeuft (kleine Volumen langsam = Start/Stopp faellt weniger ins Gewicht),
    begrenzt auf [min_rate, max_rate]. Eine vorgegebene Rate ausserhalb der Grenzen ist ein Fehler."""
    volume_ml = float(volume_ml)
    if volume_ml <= 0:
        raise ValueError(f"Volumen {volume_ml} mL muss > 0 sein")
    if rate is not None and str(rate).strip() != "" and float(rate) != 0:
        rate = float(rate)
        if not settings.min_rate_ml_min <= rate <= settings.max_rate_ml_min:
            raise ValueError(f"Flussrate {rate} mL/min ausserhalb {settings.min_rate_ml_min}-"
                             f"{settings.max_rate_ml_min} mL/min (dosing: min/max_rate_ml_min)")
        return rate
    wanted = volume_ml / (settings.min_dose_seconds / 60.0)
    return max(settings.min_rate_ml_min, min(settings.max_rate_ml_min, wanted))


class Step:
    """Ein Schritt einer Zugabe. kind: 'valve' (port), 'pump' (volume_ml, rate_ml_min, role), 'pause' (seconds).
    role: 'reagent' (zaehlt als zugegebenes Reagenz) oder 'water' (Spuel-/Fuellwasser)."""

    def __init__(self, kind, port=None, volume_ml=None, rate_ml_min=None, role=None, seconds=None, label=None):
        self.kind, self.port, self.volume_ml = kind, port, volume_ml
        self.rate_ml_min, self.role, self.seconds = rate_ml_min, role, seconds
        self.label = label        # Name der Zugabe im Rezept (z.B. "Leitsalz"), None bei Einzelzugaben

    @property
    def duration_s(self) -> float:
        if self.kind == "pump":
            return 60.0 * self.volume_ml / self.rate_ml_min
        if self.kind == "pause":
            return self.seconds
        return 0.0

    def __repr__(self):
        if self.kind == "valve":
            return f"Ventil->Port {self.port}"
        if self.kind == "pump":
            return f"{self.role} {self.volume_ml * 1000:g} uL @ {self.rate_ml_min:g} mL/min"
        if self.kind == "ph":
            return "pH messen"
        return f"Pause {self.seconds:g} s"

    def __eq__(self, other):
        return isinstance(other, Step) and repr(self) == repr(other)

    __hash__ = None


def plan_addition(port, volume_ml, settings: DosingSettings, rate=None, repeats=1, pause_s=0.0,
                  positions=None) -> list:
    """Schrittliste fuer `repeats` Zugaben von je volume_ml aus `port`.
    Reagenz-Port: Ventil, Dosis, Ventil auf Wasser, Spuelen. Wasser-Port: Ventil, Volumen (kein Spuelen).
    positions: Anzahl Ventilpositionen (None = unbekannt, dann keine Obergrenze pruefbar)."""
    port_f = float(port)
    if port_f != int(port_f):
        raise ValueError(f"Port {port!r} ist keine ganze Zahl")
    port = int(port_f)
    if port < 1 or (positions is not None and port > int(positions)):
        raise ValueError(f"Port {port} gibt es nicht (Ventil hat "
                         f"{positions if positions is not None else '?'} Positionen)")
    repeats_f = float(repeats)
    if repeats_f != int(repeats_f) or repeats_f < 1:
        raise ValueError(f"Wiederholungen {repeats!r} muessen eine ganze Zahl >= 1 sein")
    pause_s = float(pause_s or 0.0)
    if pause_s < 0:
        raise ValueError(f"Pause {pause_s} s darf nicht negativ sein")
    volume_ml = float(volume_ml)
    dose_rate = choose_rate(volume_ml, settings, rate)
    steps = []
    for index in range(int(repeats_f)):
        if index and pause_s:
            steps.append(Step("pause", seconds=pause_s))
        if port == settings.water_port:
            if not index:
                steps.append(Step("valve", port=port))
            steps.append(Step("pump", volume_ml=volume_ml, rate_ml_min=dose_rate, role="water"))
        else:
            flush = settings.flush_volume_ml
            steps.append(Step("valve", port=port))
            steps.append(Step("pump", volume_ml=volume_ml, rate_ml_min=dose_rate, role="reagent"))
            steps.append(Step("valve", port=settings.water_port))
            steps.append(Step("pump", volume_ml=flush, rate_ml_min=choose_rate(flush, settings, rate),
                              role="water"))
    return steps


def parse_additions(text) -> list:
    """Rezeptzeile -> Liste (label, port, volume_ml). Eintraege mit ';' getrennt, je Eintrag
    'Name=port:volumen' oder 'Name=volumen' (ohne Port = Wasser-Port) oder ohne Name 'port:volumen'.
    Volumen 0 oder leer = Eintrag entfaellt (so lassen sich Zugaben im Frontend "ausschalten");
    Port 0 ebenso (Routinen mit EINEM Volumen fuer mehrere Ports, z.B. vorfuellen: nicht genutzte Ports = 0).
    Beispiel: 'Leitsalz=3:5;Wasser=20;Saeure=4:1.2;NaOH=5:0' -> drei Zugaben, NaOH entfaellt."""
    additions = []
    if text is None:
        return additions
    for raw in str(text).split(";"):
        entry = raw.strip()
        if not entry:
            continue
        label, _, spec = entry.rpartition("=")
        label, spec = label.strip(), spec.strip()
        if ":" in spec:
            port_text, _, volume_text = spec.partition(":")
            port_text = port_text.strip()
        else:
            port_text, volume_text = "", spec
        volume_text = volume_text.strip()
        if volume_text in ("", "None"):
            continue
        try:
            volume_ml = float(volume_text)
        except ValueError:
            raise ValueError(f"Rezept: Volumen {volume_text!r} in {entry!r} ist keine Zahl")
        if volume_ml < 0:
            raise ValueError(f"Rezept: Volumen {volume_ml} mL in {entry!r} darf nicht negativ sein")
        if volume_ml == 0:
            continue
        if port_text in ("", "None"):
            port = None
        else:
            try:
                port_f = float(port_text)
            except ValueError:
                raise ValueError(f"Rezept: Port {port_text!r} in {entry!r} ist keine Zahl")
            if port_f != int(port_f):
                raise ValueError(f"Rezept: Port {port_text!r} in {entry!r} ist keine ganze Zahl")
            port = int(port_f)
            if port == 0:
                continue
        additions.append((label or (f"Port {port}" if port is not None else "Wasser"), port, volume_ml))
    return additions


def _number_or_zero(value) -> float:
    if value is None or str(value).strip() in ("", "None"):
        return 0.0
    return float(value)


def plan_recipe(additions, settings: DosingSettings, target_volume_ml=None, pause_s=0.0,
                start_volume_ml=0.0, positions=None) -> list:
    """Schrittliste fuer ein Rezept: die Zugaben aus `additions` (Liste (label, port, volume_ml), port None =
    Wasser-Port) der Reihe nach, jede Reagenz-Zugabe mit Spuelen, dazwischen `pause_s` Sekunden Ruehrzeit.
    target_volume_ml > 0: am Ende mit Wasser auffuellen, bis start_volume_ml + alles Gefoerderte das
    Zielvolumen erreicht. Passt das Rezept samt Spuelwasser nicht hinein -> ValueError, nichts laeuft an."""
    target_volume_ml = _number_or_zero(target_volume_ml)
    start_volume_ml = _number_or_zero(start_volume_ml)
    pause_s = _number_or_zero(pause_s)
    if target_volume_ml < 0 or start_volume_ml < 0:
        raise ValueError("Rezept: Zielvolumen und Startvolumen duerfen nicht negativ sein")
    if pause_s < 0:
        raise ValueError(f"Rezept: Pause {pause_s} s darf nicht negativ sein")
    if not additions and target_volume_ml <= 0:
        raise ValueError("Rezept: keine Zugabe mit Volumen > 0 und kein Zielvolumen - nichts zu tun")
    steps = []
    last_port = None

    def append(label, port, volume_ml):
        nonlocal last_port
        if steps and pause_s:
            steps.append(Step("pause", seconds=pause_s, label=label))
        for step in plan_addition(port, volume_ml, settings, positions=positions):
            if step.kind == "valve" and step.port == last_port:
                continue                              # Ventil steht schon dort
            step.label = label
            steps.append(step)
            if step.kind == "valve":
                last_port = step.port

    for label, port, volume_ml in additions:
        append(label, settings.water_port if port is None else port, volume_ml)
    delivered = start_volume_ml + plan_totals(steps)["total_ml"]
    if target_volume_ml > 0:
        fill_ml = target_volume_ml - delivered
        if fill_ml < -1e-9:
            raise ValueError(f"Rezept ergibt {delivered:.3f} mL (Zugaben + Spuelwasser + Startvolumen), "
                             f"mehr als das Zielvolumen {target_volume_ml:.3f} mL - Zielvolumen erhoehen oder "
                             f"Zugaben verkleinern")
        if fill_ml > 1e-9:
            append(f"Auffuellen auf {target_volume_ml:g} mL", settings.water_port, fill_ml)
    return steps


def min_fill_addition(min_fill_fraction, target_volume_ml, present_ml):
    """Mindestfuellstand vor der pH-Regelung (Vorgabe 01.12.2026): vor der ersten pH-Messung muessen mindestens
    min_fill_fraction (z.B. 0.5) des Zielvolumens im Reaktor sein, sonst wird mit Wasser nachgefuellt.
    present_ml = tatsaechlicher Fuellstand (Startvolumen + feste Zugaben + Spuelwasser).
    Rueckgabe: Rezepteintrag (label, None = Wasser-Port, mL) oder None, wenn nichts fehlt. Ohne Zielvolumen (0)
    oder mit Anteil 0 gibt es keine Pruefung."""
    fraction = _number_or_zero(min_fill_fraction)
    if not 0 <= fraction <= 1:
        raise ValueError(f"min_fill_fraction {fraction} muss zwischen 0 und 1 liegen")
    target_volume_ml = _number_or_zero(target_volume_ml)
    missing = fraction * target_volume_ml - present_ml
    if missing <= 1e-9:
        return None
    return (f"Mindestfuellstand {fraction * 100:g} % von {target_volume_ml:g} mL: {missing:.2f} mL Wasser", None,
            missing)


class PhRegelung:
    """pH-Regelung nach der fachlichen Vorgabe (11.11.2026).

    Vier Flaschen an festen Ports (dosing: ph_ports): Base stark, Base schwach, Saeure stark, Saeure schwach.
    Vier Schritte in fester Reihenfolge:
        1 stark/vol_gross -> 2 stark/vol_klein -> 3 schwach/vol_gross -> 4 schwach/vol_klein
    Je Messung:
      - pH im Fenster ziel +- toleranz: fertig.
      - Richtung nach dem aktuellen pH: unter dem Ziel Base (hebt), ueber dem Ziel Saeure (senkt).
      - Schritt: erste Dose 1; liegt der pH auf derselben Seite des Ziels wie vor der letzten Dose, bleibt der
        Schritt; hat er die Seite gewechselt (ueber-/unterschossen), naechster Schritt, hoechstens 4, nie zurueck.
      - Im Schritt 4 (24.11.2026): jeder weitere Seitenwechsel halbiert die Dose (vol_klein/2, /4, /8 ...),
        gleiche Seite = Dose bleibt. Keine Untergrenze ausser der Notbremse max_additions; die Pumpe faehrt
        kleine Volumen mit min_rate_ml_min (choose_rate).
      - Dreifache Dose (24.11.2026): hat sich der pH nach der ERSTEN Dose aus einer starken Flasche (starke
        Base bzw. starke Saeure) um weniger als MIN_RESPONSE geaendert und die naechste Dose kommt aus derselben
        Flasche, wird sie einmalig verdreifacht. Danach normal weiter, auch wenn der pH wieder nicht reagiert.
      - Fehlt die Flasche der noetigen Staerke (Port 0), wird die andere Staerke derselben Richtung genommen.
      - Abbruch nur, wenn Dose + Spuelmenge nicht mehr unter das Zielvolumen passen (11.11.2026:
        keine "pH reagiert nicht"-Pruefung mehr, die war zu streng). Notbremse: max_additions Dosen.
    Nach erreichtem Ziel: fill_after -> mit Wasser auf target_volume_ml auffuellen (0 = nicht), und zwar in
    FILL_PORTIONS Portionen (25.11.2026): die Portion ist 1/FILL_PORTIONS der Auffuellmenge beim ersten
    Treffer und bleibt fuer den Lauf fest. Nach jeder Portion wait_s warten und messen; pH im Fenster -> naechste
    Portion, sonst weiter regeln wie oben (gleicher Schritt, gleiche Halbierung - kein Rueckweg zu grossen Dosen),
    jede Dose samt Spuelwasser geht vom Restwasser ab. Die letzte Portion ist der Rest. Zielvolumen voll und pH im
    Fenster -> fertig (Endwert im Log); voll und pH nicht im Fenster -> Abbruch wie bei jeder Dose."""

    STAGES = (("stark", "gross"), ("stark", "klein"), ("schwach", "gross"), ("schwach", "klein"))
    MIN_RESPONSE = 0.1          # so viel muss sich der pH nach der ersten starken Dose mindestens aendern
    BOOST_FACTOR = 3            # sonst einmalig das Vielfache der Dose
    FILL_PORTIONS = 5           # Auffuellen in so vielen Portionen, dazwischen pH messen (25.11.2026: 10; seit 16.12.2026: 5)

    def __init__(self, target_ph, tolerance, vol_gross, vol_klein, wait_s, target_volume_ml, start_volume_ml,
                 settings: DosingSettings, positions=None, max_additions=40):
        if settings.ph_ports is None:
            raise ValueError("dosing: ph_ports fehlt - die Flaschen der pH-Regelung muessen in der Konfiguration stehen")
        self.ports = {}
        for key, port in settings.ph_ports.items():
            direction = "Base" if key.startswith("base") else "Saeure"
            strength = key.split("_", 1)[1]
            self.ports[(direction, strength)] = parse_port(port, settings, positions)
        self.target_ph = float(target_ph)
        self.tolerance = float(tolerance)
        self.vol_gross, self.vol_klein = float(vol_gross), float(vol_klein)
        self.wait_s = _number_or_zero(wait_s)
        self.target_volume_ml = _number_or_zero(target_volume_ml)
        self.start_volume_ml = _number_or_zero(start_volume_ml)
        self.max_additions = int(float(max_additions))
        self.fill_after = True
        if not 0 < self.target_ph < 14:
            raise ValueError(f"Ziel-pH {self.target_ph} ausserhalb 0-14")
        if self.tolerance <= 0:
            raise ValueError(f"Toleranz {self.tolerance} muss > 0 sein")
        if not 0 < self.vol_klein <= self.vol_gross:
            raise ValueError(f"Dosen: 0 < vol_klein ({self.vol_klein}) <= vol_gross ({self.vol_gross}) verletzt")
        if self.wait_s < 0 or self.target_volume_ml < 0 or self.start_volume_ml < 0:
            raise ValueError("Wartezeit, Zielvolumen und Startvolumen duerfen nicht negativ sein")
        if self.target_volume_ml and self.start_volume_ml >= self.target_volume_ml:
            raise ValueError(f"Startvolumen {self.start_volume_ml} mL >= Zielvolumen {self.target_volume_ml} mL - kein "
                             f"Platz fuer Dosen")
        for direction in ("Base", "Saeure"):
            if self.ports.get((direction, "stark")) is None and self.ports.get((direction, "schwach")) is None:
                raise ValueError(f"dosing: ph_ports: keine Flasche fuer {direction} (beide Ports 0)")
        self.additions = 0
        self.stage = 0             # Index in STAGES
        self.halvings = 0          # Seitenwechsel im letzten Schritt: Dose = vol_klein / 2**halvings
        self.history = []          # (Richtung, pH vor der Dose, Schritt, benutzte Staerke) je Dose
        self.strong_doses = {"Base": 0, "Saeure": 0}   # Dosen je starker Flasche (fuer die Dreifach-Dose)
        self.boosted = set()       # Richtungen, deren starke Flasche die Dreifach-Dose schon bekommen hat
        self.fill_portion_ml = None   # Groesse einer Wasserportion, festgelegt beim ersten Treffer des Ziel-pH
        self.fill_portions = 0        # bisher gepumpte Wasserportionen

    def decide(self, ph, delivered_ml, settings: DosingSettings):
        """None = Ziel erreicht; sonst (port, dose_ml, label). RuntimeError = Abbruch."""
        delta = self.target_ph - ph
        if abs(delta) <= self.tolerance:
            return None
        direction = "Base" if delta > 0 else "Saeure"
        reason = "erste Dose"
        if self.history:
            if direction != self.history[-1][0]:
                if self.stage < len(self.STAGES) - 1:
                    self.stage += 1
                    reason = "Seite gewechselt, naechster Schritt"
                else:
                    self.halvings += 1
                    reason = f"Seite gewechselt, letzter Schritt: Dose zum {self.halvings}. Mal halbiert"
            else:
                reason = "gleiche Seite, Schritt bleibt"
        if self.additions >= self.max_additions:
            raise RuntimeError(f"Ziel-pH nach {self.additions} Dosen nicht erreicht (pH {ph:.2f}, Ziel {self.target_ph:g})")
        strength, size = self.STAGES[self.stage]
        port = self.ports.get((direction, strength))
        used_strength = strength
        if port is None:
            used_strength = "schwach" if strength == "stark" else "stark"
            port = self.ports.get((direction, used_strength))
            reason += f", keine {strength}e Flasche -> {used_strength}"
        dose = self.vol_gross if size == "gross" else self.vol_klein / 2 ** self.halvings
        if (self.history and used_strength == "stark" and direction not in self.boosted
                and self.history[-1][0] == direction and self.history[-1][3] == "stark"
                and self.strong_doses[direction] == 1 and abs(ph - self.history[-1][1]) < self.MIN_RESPONSE):
            dose *= self.BOOST_FACTOR
            self.boosted.add(direction)
            reason += (f", pH nach der ersten starken Dose nur um {abs(ph - self.history[-1][1]):.2f} geaendert -> "
                       f"einmalig {self.BOOST_FACTOR}-fache Dose")
        if self.target_volume_ml:
            room = self.target_volume_ml - self.start_volume_ml - delivered_ml
            if dose + settings.flush_volume_ml > room + 1e-9:
                raise RuntimeError(f"Zielvolumen {self.target_volume_ml:g} mL erreicht (noch {max(room, 0):.2f} mL frei), "
                                   f"Ziel-pH nicht erreicht: pH {ph:.2f}, Ziel {self.target_ph:g}")
        self.additions += 1
        if used_strength == "stark":
            self.strong_doses[direction] += 1
        self.history.append((direction, ph, self.stage, used_strength))
        label = (f"Dose {self.additions}, Schritt {self.stage + 1}: {used_strength}e {direction} {dose * 1000:g} uL "
                 f"(Port {port}, pH {ph:.2f}, Ziel {self.target_ph:g}) - {reason}")
        return port, dose, label


def parse_port(value, settings: DosingSettings, positions=None):
    """Ventil-Port aus einer Eingabe: None bei 0/leer (Flasche nicht vorhanden), sonst ganze Zahl 1..positions,
    nicht der Wasser-Port."""
    port = _number_or_zero(value)
    if port != int(port):
        raise ValueError(f"Port {value!r} ist keine ganze Zahl")
    port = int(port)
    if port == 0:
        return None
    if port == settings.water_port:
        raise ValueError(f"Port {port} ist der Wasser-Port")
    if port < 1 or (positions is not None and port > int(positions)):
        raise ValueError(f"Port {port} gibt es nicht (Ventil hat {positions if positions is not None else '?'} Positionen)")
    return port


def plan_totals(steps) -> dict:
    """Summe der Schrittliste: Reagenz, Wasser, Gesamtvolumen in den Reaktor (mL) und Dauer (s, ohne Ventil)."""
    reagent = sum(s.volume_ml for s in steps if s.kind == "pump" and s.role == "reagent")
    water = sum(s.volume_ml for s in steps if s.kind == "pump" and s.role == "water")
    return {"reagent_ml": reagent, "water_ml": water, "total_ml": reagent + water,
            "duration_s": sum(s.duration_s for s in steps)}


class NoPhValueYet(RuntimeError):
    """Noch kein (oder nur ein veralteter) pH-Wert - kann sich geben, wenn das Messgeraet gerade erst anlaeuft."""


class _Run:
    def __init__(self, steps, title):
        self.steps = list(steps)
        self.title = title
        self.index = 0
        self.open = True          # False nach finished/failed/cancelled
        self.timer = None         # laufender IDelayedCall (Dosierzeit, Pause, Ventil-Nachfrage)
        self.watchdog = None
        self.pump_running = False
        self.reagent_port = None  # Port, dessen Reagenz evtl. noch im Schlauch steht
        self.label = None         # Zugabe des Rezepts, die gerade laeuft (Observable dosing_addition)
        self.ph_loop = None       # PhRegelung bei regulate_ph/add_recipe_ph, sonst None
        self.dosed_ml = 0.0
        self.flushed_ml = 0.0


class ValveDosingMixIn:
    """Siehe Modulkopf. Oeffentliche Methoden (aus der Konfiguration: [pump1, add_from_port, [], {...}]):
    add_from_port, pump_water, add_recipe."""

    _dosing_settings = None
    _dosing_valve = None
    _dosing_ph_device = None
    _dosing = None                         # aktueller/letzter _Run
    _dosing_now = staticmethod(time.time)  # Tests setzen eine task.Clock ein
    WATCHDOG_MARGIN_S = 15.0               # so viel laenger als geplant darf ein Schritt dauern

    def _init_dosing(self, dosing):
        self._dosing_settings = None if dosing is None else DosingSettings(dosing)
        self._dosing_valve = None
        self._dosing = None

    def link_devices(self, devices_and_channels):
        """Von Setup nach dem Verbinden aller Geraete aufgerufen: das Ventil aufloesen."""
        if self._dosing_settings is None:
            return
        try:
            self._dosing_valve = devices_and_channels[self._dosing_settings.valve]
        except KeyError:
            self.log.error("dosing: Ventil {valve} ist kein verbundenes Geraet - Zugaben scheitern, bis es in der "
                           "Konfiguration eingetragen und erreichbar ist.", valve=self._dosing_settings.valve)
        self._dosing_ph_device = None
        if self._dosing_settings.ph_device is not None:
            try:
                self._dosing_ph_device = devices_and_channels[self._dosing_settings.ph_device]
            except KeyError:
                self.log.error("dosing: pH-Geraet {name} ist kein verbundenes Geraet - die pH-Schleife scheitert, bis es "
                               "in der Konfiguration eingetragen und erreichbar ist.", name=self._dosing_settings.ph_device)

    # -- oeffentliche Befehle ------------------------------------------------------------------------

    def add_from_port(self, port, volume, rate=None, repeats=1, pause_s=0.0, **kwargs):
        """`repeats` Zugaben von je `volume` mL aus Ventil-Port `port`, jede gefolgt von der Spuelmenge
        Wasser. rate (mL/min) leer/0 = automatisch. Die Pumpe ist bis zum Ende Busy.
        Aus dem Wasser-Port: nur das Volumen, kein Spuelschritt."""
        return self._dosing_request(
            f"Zugabe Port {port}",
            lambda settings, positions: plan_addition(port, volume, settings, rate, repeats, pause_s,
                                                      positions=positions))

    def pump_water(self, volume, rate=None, repeats=1, pause_s=0.0, **kwargs):
        """`repeats` mal `volume` mL Wasser (Wasser-Port) foerdern: Spuelen, Schlauch fuellen, Auffuellen
        und Auswiegen der Dosiergenauigkeit."""
        return self._dosing_request(
            "Wasser",
            lambda settings, positions: plan_addition(settings.water_port, volume, settings, rate, repeats,
                                                      pause_s, positions=positions))

    def add_recipe(self, additions, target_volume=None, pause_s=0.0, start_volume=0.0, title="Ansatz", **kwargs):
        """Rezept: mehrere Zugaben nacheinander, dann mit Wasser auf `target_volume` mL auffuellen.
        additions: Rezeptzeile 'Name=port:volumen;Name=volumen;...' (siehe parse_additions; Volumen 0 =
        Eintrag entfaellt, ohne Port = Wasser). pause_s: Ruehrzeit zwischen den Zugaben. start_volume:
        was schon im Reaktor ist (zaehlt zum Zielvolumen). Die Pumpe ist bis zum Ende Busy.
        Passt das Rezept nicht ins Zielvolumen, bewegt sich nichts und der Lauf endet als Failed.
        title: Name im Log und in den Meldungen (vorfuellen nutzt denselben Baustein)."""
        return self._dosing_request(
            str(title),
            lambda settings, positions: plan_recipe(parse_additions(additions), settings, target_volume,
                                                    pause_s, start_volume, positions=positions))

    def regulate_ph(self, target_ph, tolerance=0.2, vol_gross=0.2, vol_klein=0.05, wait_s=30, target_volume=0,
                    start_volume=0, title="pH-Regelung", min_fill_fraction=0, **kwargs):
        """Routine ph_regelung: pH in vier Schritten auf target_ph +- tolerance regeln (PhRegelung, Flaschen aus
        dosing: ph_ports; im vierten Schritt wird die Dose bei jedem Seitenwechsel halbiert), danach mit Wasser auf
        target_volume auffuellen (0 = nicht) - in fuenf Portionen mit pH-Messung und Nachregeln dazwischen. Die Pumpe
        ist bis zum Ende Busy. Das Messgeraet muss waehrenddessen messen (Routine: [liquiline, start_measuring, ...]).
        min_fill_fraction (01.12.2026): liegt start_volume unter diesem Anteil von target_volume, wird vor der
        ersten Messung mit Wasser bis dorthin nachgefuellt, dann wait_s gewartet (siehe min_fill_addition)."""
        def plan(settings, positions):
            self._dosing_check_ph(settings)
            step = Step("ph", label="pH messen")
            step.loop = PhRegelung(target_ph, tolerance, vol_gross, vol_klein, wait_s, target_volume, start_volume,
                                   settings, positions)
            steps = []
            top_up = min_fill_addition(min_fill_fraction, step.loop.target_volume_ml, step.loop.start_volume_ml)
            if top_up:
                steps = plan_recipe([top_up], settings, target_volume_ml=0, start_volume_ml=start_volume,
                                    positions=positions)
                if step.loop.wait_s:
                    steps.append(Step("pause", seconds=step.loop.wait_s, label="Warten vor der pH-Messung"))
            return steps + [step]
        return self._dosing_request(str(title), plan)

    def add_recipe_ph(self, additions, target_ph, tolerance=0.2, vol_gross=0.2, vol_klein=0.05, wait_s=30,
                      target_volume=0, pause_s=0.0, start_volume=0.0, vol_naoh=0.0, title="Ansatz",
                      min_fill_fraction=0, **kwargs):
        """Routine ansatz: erst die festen Zugaben aus `additions` (wie add_recipe, ohne Auffuellen), dann
        vol_naoh mL NaOH aus dem Port der starken Base (dosing: ph_ports base_stark; aequimolare Menge, von Hand
        gerechnet; 0 = keine), dann wait_s warten, dann die pH-Regelung wie regulate_ph, zum Schluss mit Wasser
        auf target_volume auffuellen. Vor dem Start: passen die festen Zugaben samt Spuelwasser nicht ins
        Zielvolumen -> Failed ohne Bewegung.
        min_fill_fraction (01.12.2026): sind nach den festen Zugaben (samt Spuelwasser und Startvolumen) weniger
        als dieser Anteil von target_volume im Reaktor, kommt nach dem NaOH Wasser bis dorthin dazu (siehe
        min_fill_addition), erst dann wait_s und die pH-Regelung."""
        def plan(settings, positions):
            self._dosing_check_ph(settings)
            loop = PhRegelung(target_ph, tolerance, vol_gross, vol_klein, wait_s, target_volume, start_volume,
                              settings, positions)
            parsed = additions(settings) if callable(additions) else parse_additions(additions)
            naoh_ml = _number_or_zero(vol_naoh)
            if naoh_ml < 0:
                raise ValueError(f"vol_naoh {naoh_ml} mL darf nicht negativ sein")
            if naoh_ml > 0:
                naoh_port = settings.ph_ports.get("base_stark") or 0
                if not naoh_port:
                    raise ValueError("vol_naoh > 0, aber dosing: ph_ports hat keine starke Base (base_stark = 0)")
                parsed.append(("NaOH", naoh_port, naoh_ml))
            steps = plan_recipe(parsed, settings, target_volume_ml=0, pause_s=pause_s,
                                start_volume_ml=start_volume, positions=positions) if parsed else []
            fixed = loop.start_volume_ml + plan_totals(steps)["total_ml"]
            if loop.target_volume_ml and fixed > loop.target_volume_ml + 1e-9:
                raise ValueError(f"Rezept ergibt {fixed:.3f} mL (Zugaben + Spuelwasser + Startvolumen), mehr als das "
                                 f"Zielvolumen {loop.target_volume_ml:.3f} mL - Zielvolumen erhoehen oder Zugaben "
                                 f"verkleinern")
            top_up = min_fill_addition(min_fill_fraction, loop.target_volume_ml, fixed)
            if top_up:
                parsed.append(top_up)
                steps = plan_recipe(parsed, settings, target_volume_ml=0, pause_s=pause_s,
                                    start_volume_ml=start_volume, positions=positions)
            if steps and loop.wait_s:
                steps.append(Step("pause", seconds=loop.wait_s, label="Warten vor der pH-Messung"))
            step = Step("ph", label="pH messen")
            step.loop = loop
            steps.append(step)
            return steps
        return self._dosing_request(str(title), plan)

    ANSATZ_ORDER = "leitsalz,wasser,carbonsaeure"   # Reihenfolge der festen Zugaben in ansatz (Routine ansatz)
    ANSATZ_ADDITIONS = {"leitsalz": ("Leitsalz", "leitsalz"), "wasser": ("Wasser", None),
                        "carbonsaeure": ("Carbonsaeure", "carbonsaeure")}

    def prepare_solution(self, vol_leitsalz=0.0, vol_wasser=0.0, vol_carbonsaeure=0.0, vol_naoh=0.0, target_ph=7.0,
                         tolerance=0.2, vol_gross=0.2, vol_klein=0.05, wait_s=30, target_volume=0, pause_s=0.0,
                         start_volume=0.0, title="Ansatz", order=ANSATZ_ORDER, min_fill_fraction=0, saeuren="",
                         **kwargs):
        """Routine ansatz mit festen Ports (11.11.2026): Leitsalz (dosing: ansatz_ports leitsalz) -> Wasser ->
        Carbonsaeure (ansatz_ports carbonsaeure) -> NaOH (ph_ports base_stark, aequimolar, von Hand gerechnet) ->
        wait_s -> pH-Regelung wie regulate_ph -> Auffuellen auf target_volume. Volumen 0 = Zugabe entfaellt.
        Im Frontend werden nur Volumina eingegeben, keine Ports.
        order: Reihenfolge der drei festen Zugaben, Namen aus ANSATZ_ADDITIONS mit Komma getrennt (Routine
        ansatz_neu, 23.11.2026: "carbonsaeure,leitsalz,wasser"). NaOH kommt immer danach. Jeder Name genau einmal.
        saeuren (17.12.2026): einzelne Carbonsaeuren "Name=mL;Name=mL" (z.B. "n-C4=1.2;n-C6=6.25"), Ports aus
        dosing: ansatz_ports carbonsaeuren. Menge 0 = Saeure entfaellt. Sie kommen an der Stelle "carbonsaeure" der
        Reihenfolge, nacheinander in der Reihenfolge ihrer Ports, jede mit Wasser nachgespuelt."""
        volumes = {"leitsalz": vol_leitsalz, "wasser": vol_wasser, "carbonsaeure": vol_carbonsaeure}
        keys = [k.strip().lower() for k in str(order).split(",") if k.strip()]

        def additions(settings):
            if sorted(keys) != sorted(self.ANSATZ_ADDITIONS):
                raise ValueError(f"order {order!r}: erwartet jeden der Namen {', '.join(self.ANSATZ_ADDITIONS)} "
                                 f"genau einmal")
            if settings.ansatz_ports is None:
                raise ValueError("dosing: ansatz_ports fehlt - die Ports fuer Leitsalz und Carbonsaeure muessen in der "
                                 "Konfiguration stehen")
            parsed = []
            for label, key, volume in ((*self.ANSATZ_ADDITIONS[k], volumes[k]) for k in keys):
                if key == "carbonsaeure":
                    parsed.extend(einzelne_saeuren(settings))
                volume_ml = _number_or_zero(volume)
                if volume_ml < 0:
                    raise ValueError(f"{label}: Volumen {volume_ml} mL darf nicht negativ sein")
                if volume_ml == 0:
                    continue
                if key is None:
                    parsed.append((label, None, volume_ml))
                    continue
                port = settings.ansatz_ports.get(key) or 0
                if not port:
                    raise ValueError(f"{label}: Volumen {volume_ml} mL, aber dosing: ansatz_ports hat keinen Port fuer {key}")
                parsed.append((label, port, volume_ml))
            return parsed

        def einzelne_saeuren(settings):
            bekannt = {name.lower(): (name, port) for name, port in settings.carbonsaeuren.items()}
            gewaehlt = []
            for eintrag in str(saeuren or "").split(";"):
                if not eintrag.strip():
                    continue
                name, trenner, volume = eintrag.partition("=")
                name = name.strip()
                if not trenner:
                    raise ValueError(f"saeuren: {eintrag!r} ist nicht Name=mL")
                volume_ml = _number_or_zero(volume.strip().replace(",", "."))
                if volume_ml < 0:
                    raise ValueError(f"Carbonsaeure {name}: Volumen {volume_ml} mL darf nicht negativ sein")
                if volume_ml == 0:
                    continue
                if name.lower() not in bekannt:
                    raise ValueError(f"Carbonsaeure {name}: steht nicht unter dosing: ansatz_ports carbonsaeuren "
                                     f"(bekannt: {', '.join(settings.carbonsaeuren) or 'keine'})")
                name, port = bekannt[name.lower()]
                if not port:
                    raise ValueError(f"Carbonsaeure {name}: Volumen {volume_ml} mL, aber kein Port eingetragen "
                                     f"(dosing: ansatz_ports carbonsaeuren {name}: 0)")
                gewaehlt.append((port, f"Carbonsaeure {name}", volume_ml))
            return [(label, port, volume_ml) for port, label, volume_ml in sorted(gewaehlt)]
        return self.add_recipe_ph(additions, target_ph, tolerance, vol_gross, vol_klein, wait_s, target_volume, pause_s,
                                  start_volume, vol_naoh, title, min_fill_fraction=min_fill_fraction)

    def _dosing_check_ph(self, settings):
        if settings.ph_device is None:
            raise ValueError("dosing: kein ph_device eingetragen - die pH-Regelung weiss nicht, wo sie messen soll")
        if self._dosing_ph_device is None:
            raise ValueError(f"pH-Geraet {settings.ph_device} ist nicht verbunden")
        if settings.ph_ports is None:
            raise ValueError("dosing: ph_ports fehlt - die Flaschen der pH-Regelung muessen in der Konfiguration stehen")

    # -- Ablauf ----------------------------------------------------------------------------------------

    def _dosing_emit(self, values: dict):
        self.update_observables(values, self._dosing_now())

    def _dosing_request(self, title, plan):
        """plan(settings, positions) -> Schrittliste; darf ValueError/TypeError werfen (-> Failed ohne Bewegung)."""
        error, steps = None, []
        try:
            if self._dosing_settings is None:
                raise ValueError("Geraet hat keinen Abschnitt dosing: in der Konfiguration")
            if self._dosing_valve is None:
                raise ValueError(f"Ventil {self._dosing_settings.valve} ist nicht verbunden")
            if self._dosing is not None and self._dosing.open:
                raise ValueError(f"es laeuft noch '{self._dosing.title}'")
            steps = plan(self._dosing_settings, getattr(self._dosing_valve, "positions", None))
        except (ValueError, TypeError) as exc:
            error = exc
        run = _Run(steps, title)
        for step in steps:
            if getattr(step, "loop", None) is not None:
                run.ph_loop = step.loop
        if error is None:
            self._dosing = run
        # Auch ein Eingabefehler laeuft ueber Busy + Fehlerpfad: so endet das Experiment sauber als
        # Failed, statt dass eine Ausnahme mitten im Experimentstart das Setup haengen laesst.
        condition = ObservableEqualsValueCondition(f"{title} beendet", self, DOSING_OBSERVABLE, "finished")
        wait_command = self.busy(condition)
        totals = plan_totals(steps)
        self._dosing_emit({DOSING_OBSERVABLE: "running", "dosing_step": "Start", "dosing_addition": "",
                           "dosed_ml": 0.0, "flushed_ml": 0.0, "delivered_ml": 0.0, "dosing_flow_ml_min": 0.0})
        if error is None:
            self.log.info("{title}: {n} Schritte, {reagent:.3f} mL Reagenz + {water:.3f} mL Wasser = {total:.3f} mL "
                          "in den Reaktor, ca. {seconds:.0f} s. Schritte: {steps}", title=title, n=len(steps),
                          reagent=totals["reagent_ml"], water=totals["water_ml"], total=totals["total_ml"],
                          seconds=totals["duration_s"], steps=str(steps))
            wait_command.deferred_execution.addCallback(
                lambda _: self.callLater(0, self._dosing_next, run))
        else:
            wait_command.deferred_execution.addCallback(
                lambda _: self.callLater(0, self._dosing_fail, run, error))
        return wait_command.deferred_result

    def _dosing_next(self, run):
        if not run.open:
            return
        if run.index >= len(run.steps):
            self._dosing_finish(run)
            return
        step = run.steps[run.index]
        run.index += 1
        if step.label is not None and step.label != run.label and run.ph_loop is not None:
            run.label = step.label
            self._dosing_emit({"dosing_addition": step.label})
        elif step.label is not None and step.label != run.label:
            run.label = step.label
            labels = []
            for other in run.steps:
                if other.label is not None and other.label not in labels:
                    labels.append(other.label)
            number = labels.index(step.label) + 1
            self._dosing_emit({"dosing_addition": f"{number}/{len(labels)}: {step.label}"})
            self.log.info("{title}: Zugabe {n}/{total} '{label}'", title=run.title, n=number,
                          total=len(labels), label=step.label)
        if step.kind == "valve":
            deferred, limit = self._dosing_valve_step(run, step), self._dosing_settings.valve_timeout_s
        elif step.kind == "pump":
            deferred, limit = self._dosing_pump_step(run, step), step.duration_s
        elif step.kind == "ph":
            deferred, limit = self._dosing_ph_step(run, step), self._dosing_settings.ph_max_age_s + 1.0
        else:
            deferred, limit = self._dosing_pause_step(run, step), step.duration_s

        def expired():
            run.watchdog = None
            self._dosing_fail(run, RuntimeError(f"Schritt '{step}' nicht innerhalb von "
                                                f"{limit + self.WATCHDOG_MARGIN_S:.0f} s abgeschlossen"))
        if run.open:
            run.watchdog = self.callLater(limit + self.WATCHDOG_MARGIN_S, expired)

        def done(_):
            self._dosing_cancel_call(run, "watchdog")
            self._dosing_next(run)

        def failed(failure):
            self._dosing_cancel_call(run, "watchdog")
            self._dosing_fail(run, failure)
        deferred.addCallbacks(done, failed)

    @staticmethod
    def _dosing_cancel_call(run, name):
        call = getattr(run, name)
        setattr(run, name, None)
        try:
            if call is not None and call.active():
                call.cancel()
        except Exception:  # noqa: BLE001
            pass

    def _dosing_valve_step(self, run, step):
        """Ventil stellen und Position zuruecklesen, bis sie stimmt (oder valve_timeout_s um sind).
        Ventile ohne GET_POS-Befehl: die Bestaetigung des Stellbefehls genuegt."""
        valve, settings, port = self._dosing_valve, self._dosing_settings, step.port
        result = defer.Deferred()
        deadline = self._dosing_now() + settings.valve_timeout_s
        can_read = "GET_POS" in getattr(valve, "commands", {})
        self._dosing_emit({"dosing_step": f"Ventil auf Port {port}"})

        def settled():
            run.timer = None
            if run.open:
                if port != settings.water_port:
                    run.reagent_port = port
                self._dosing_emit({"dosing_port": port})
                result.callback(port)

        def confirmed(_=None):
            if run.open:
                run.timer = self.callLater(settings.settle_s, settled)

        def ask(_=None):
            run.timer = None
            if not run.open:
                return
            if not can_read:
                confirmed()
                return
            valve.query("GET_POS").deferred_result.addCallbacks(check, result.errback)

        def check(reply):
            try:
                position = int(float(reply.parameters["position"]))
            except (AttributeError, KeyError, TypeError, ValueError):
                position = None
            if position == port:
                confirmed()
            elif self._dosing_now() >= deadline:
                result.errback(RuntimeError(f"Ventil meldet Position {position} statt {port} "
                                            f"(nach {settings.valve_timeout_s:g} s)"))
            elif run.open:
                run.timer = self.callLater(0.5, ask)
            return None

        if run.pump_running:
            return defer.fail(RuntimeError("Ventil darf nur bei stehender Pumpe schalten"))
        valve_state = getattr(valve, "state", None)
        if valve_state in (devicestate.Stopped, devicestate.Shutdown, devicestate.Error):
            return defer.fail(RuntimeError(f"Ventil ist im Zustand {getattr(valve_state, '__name__', valve_state)} "
                                           f"und nimmt keine Befehle an"))
        try:
            command = valve.set_position(port)
        except Exception as exc:  # noqa: BLE001
            return defer.fail(exc)
        command.deferred_result.addCallbacks(ask, result.errback)
        return result

    def _dosing_pump_step(self, run, step):
        """Pumpe step.duration_s laufen lassen. Die Zeit zaehlt vom Senden des Start- bis zum Senden
        des Stoppbefehls (gleiche Framelaenge, Uebertragungszeit hebt sich auf)."""
        result = defer.Deferred()
        seconds = step.duration_s
        commands = {}
        what = "Reagenz" if step.role == "reagent" else "Wasser"
        self._dosing_emit({"dosing_step": f"{what} {step.volume_ml * 1000:g} uL bei {step.rate_ml_min:g} mL/min"})

        def sent_at(key):
            # Command.time = Zeitpunkt des (letzten) Sendens, gesetzt in commandstate.Sent.enter. Achtung:
            # deferred_execution taugt dafuer nicht - ein sofort gesendeter Befehl hat es schon gefeuert
            # und durch ein neues ersetzt, bevor man hier einen Callback anhaengen kann (Dummy-Lauf
            # 06.11.2026: 10,13 s statt 10,00 s, weil ab der Bestaetigung gezaehlt wurde).
            sent = getattr(commands.get(key), "time", None)
            return self._dosing_now() if sent is None else sent

        def stop():
            run.timer = None
            if not run.open:
                return
            commands["stop"] = self._dosing_pump_stop()
            commands["stop"].deferred_result.addCallbacks(stopped, result.errback)

        def started(_):
            if not run.open:
                return
            now = self._dosing_now()
            # dosing_flow_ml_min: Rate, solange die Pumpe foerdert, sonst 0 - im Monitoring ein Rechteck je Schritt
            self._dosing_emit({"dosing_flow_ml_min": round(step.rate_ml_min, 6)})
            if now - requested > 1.0:
                self.log.warn("{title}: Start der Pumpe erst nach {waited:.1f} s bestaetigt (Wiederholung?) - "
                              "dieses Volumen ist ungenau.", title=run.title, waited=now - requested)
            run.timer = self.callLater(max(0.0, seconds - (now - sent_at("start"))), stop)

        def stopped(_):
            run.pump_running = False
            actual = sent_at("stop") - sent_at("start")
            if step.role == "reagent":
                run.dosed_ml += step.volume_ml
            else:
                run.flushed_ml += step.volume_ml
                if step.volume_ml >= self._dosing_settings.dead_volume_ml:
                    run.reagent_port = None       # Schlauch ist wieder mit Wasser gefuellt
            self.log.info("{title}: {what} {volume:.3f} mL, Laufzeit Soll {soll:.2f} s / Ist {ist:.2f} s",
                          title=run.title, what=what, volume=step.volume_ml, soll=seconds, ist=actual)
            self._dosing_emit({"dosing_flow_ml_min": 0.0, "dosed_ml": round(run.dosed_ml, 6),
                               "flushed_ml": round(run.flushed_ml, 6),
                               "delivered_ml": round(run.dosed_ml + run.flushed_ml, 6)})
            if run.open:
                result.callback(None)

        run.pump_running = True
        requested = self._dosing_now()
        commands["start"] = self._dosing_pump_start(step.rate_ml_min, clockwise=self._dosing_settings.clockwise)
        commands["start"].deferred_result.addCallbacks(started, result.errback)
        return result

    def _dosing_pause_step(self, run, step):
        result = defer.Deferred()
        self._dosing_emit({"dosing_step": f"Pause {step.seconds:g} s"})

        def done():
            run.timer = None
            if run.open:
                result.callback(None)
        run.timer = self.callLater(step.seconds, done)
        return result

    def _dosing_read_ph(self):
        """(pH, Alter in s) vom pH-Geraet; RuntimeError, wenn kein/alter Wert oder Status nicht Good."""
        settings, device = self._dosing_settings, self._dosing_ph_device
        try:
            timestamp, value = device.get_latest_update(settings.ph_observable)
        except (IndexError, KeyError, AttributeError):
            raise NoPhValueYet(f"kein pH-Wert von {settings.ph_device} ({settings.ph_observable}) - misst das Geraet?")
        age = self._dosing_now() - float(timestamp)
        if age > settings.ph_max_age_s:
            raise NoPhValueYet(f"letzter pH-Wert ist {age:.0f} s alt (erlaubt {settings.ph_max_age_s:g} s) - "
                               f"{settings.ph_device} liefert nicht mehr")
        status_name = settings.ph_observable[:-len("_value")] + "_status" if settings.ph_observable.endswith("_value") else None
        if status_name:
            try:
                _, status = device.get_latest_update(status_name)
            except (IndexError, KeyError, AttributeError):
                status = None
            if status is not None and str(status) != "Good":
                raise RuntimeError(f"pH-Status ist '{status}', nicht Good - Elektrode/Zuordnung am Geraet pruefen")
        return float(value), age

    def _dosing_ph_step(self, run, step):
        """pH lesen und entscheiden: fertig, oder naechste Zugabe + Pause + erneut messen anhaengen.
        Fehlt der pH-Wert noch (das Messgeraet laeuft im selben Moment erst an) oder ist er veraltet, wird bis
        zu ph_max_age_s lang alle 0,5 s nachgesehen, erst dann ist es ein Fehler."""
        loop = getattr(step, "loop", None) or run.ph_loop
        run.ph_loop = loop
        result = defer.Deferred()
        deadline = self._dosing_now() + self._dosing_settings.ph_max_age_s
        self._dosing_emit({"dosing_step": "pH messen"})

        def attempt():
            run.timer = None
            if not run.open:
                return
            try:
                ph, _age = self._dosing_read_ph()
            except NoPhValueYet as exc:
                if self._dosing_now() < deadline:
                    self._dosing_emit({"dosing_step": "warte auf pH-Wert"})
                    run.timer = self.callLater(0.5, attempt)
                else:
                    result.errback(exc)
                return
            except RuntimeError as exc:
                result.errback(exc)
                return
            self._dosing_emit({"ph_measured": round(ph, 3), "ph_delta": round(loop.target_ph - ph, 3)})
            try:
                decision = loop.decide(ph, run.dosed_ml + run.flushed_ml, self._dosing_settings)
            except RuntimeError as exc:
                result.errback(exc)
                return
            if decision is None:
                self._dosing_emit({"ph_additions": loop.additions})
                if not (loop.fill_after and loop.target_volume_ml):
                    self.log.info("{title}: pH {ph:.2f} liegt im Ziel {target:g} +- {tol:g} nach {n} Zugaben.",
                                  title=run.title, ph=ph, target=loop.target_ph, tol=loop.tolerance, n=loop.additions)
                    result.callback(None)
                    return
                remaining = loop.target_volume_ml - loop.start_volume_ml - (run.dosed_ml + run.flushed_ml)
                if loop.fill_portion_ml is None:
                    loop.fill_portion_ml = max(remaining, 0.0) / loop.FILL_PORTIONS
                    self.log.info("{title}: pH {ph:.2f} liegt im Ziel {target:g} +- {tol:g} nach {n} Zugaben. Auffuellen "
                                  "auf {vol:g} mL: noch {rest:.3f} mL Wasser in {k} Portionen je {portion:.3f} mL, nach "
                                  "jeder Portion wird der pH geprueft und bei Bedarf nachgeregelt.",
                                  title=run.title, ph=ph, target=loop.target_ph, tol=loop.tolerance, n=loop.additions,
                                  vol=loop.target_volume_ml, rest=max(remaining, 0.0), k=loop.FILL_PORTIONS,
                                  portion=loop.fill_portion_ml)
                if remaining > 1e-9:
                    self._dosing_fill_portion(run, loop, ph, remaining)
                else:
                    self.log.info("{title}: Zielvolumen {vol:g} mL voll, Endwert pH {ph:.2f} liegt im Ziel {target:g} "
                                  "+- {tol:g} ({n} Zugaben, {k} Wasserportionen).",
                                  title=run.title, vol=loop.target_volume_ml, ph=ph, target=loop.target_ph,
                                  tol=loop.tolerance, n=loop.additions, k=loop.fill_portions)
                result.callback(None)
                return
            self._dosing_ph_schedule(run, loop, ph, decision)
            result.callback(None)

        attempt()
        return result

    def _dosing_ph_schedule(self, run, loop, ph, decision):
        port, dose, label = decision
        self.log.info("{title}: pH {ph:.2f}, Ziel {target:g} -> {label}", title=run.title, ph=ph,
                      target=loop.target_ph, label=label)
        new_steps = plan_addition(port, dose, self._dosing_settings,
                                  positions=getattr(self._dosing_valve, "positions", None))
        for new in new_steps:
            new.label = label
        if loop.wait_s:
            new_steps.append(Step("pause", seconds=loop.wait_s, label=label))
        new_steps.append(Step("ph", label=label))
        run.steps.extend(new_steps)
        self._dosing_emit({"ph_additions": loop.additions})

    def _dosing_fill_portion(self, run, loop, ph, remaining):
        """Naechste Wasserportion anhaengen (hoechstens fill_portion_ml, sonst der Rest), dann Pause und 'pH messen'."""
        portion = min(remaining, loop.fill_portion_ml) if loop.fill_portion_ml > 1e-9 else remaining
        rest = max(remaining - portion, 0.0)
        loop.fill_portions += 1
        label = (f"Auffuellen auf {loop.target_volume_ml:g} mL: Portion {loop.fill_portions}, {portion:.2f} mL Wasser"
                 + (f", danach noch {rest:.2f} mL" if rest > 1e-9 else " (letzte)"))
        self.log.info("{title}: pH {ph:.2f} im Ziel {target:g} +- {tol:g} -> {label}", title=run.title, ph=ph,
                      target=loop.target_ph, tol=loop.tolerance, label=label)
        new_steps = plan_addition(self._dosing_settings.water_port, portion, self._dosing_settings)
        for new in new_steps:
            new.label = label
        if loop.wait_s:
            new_steps.append(Step("pause", seconds=loop.wait_s, label=label))
        new_steps.append(Step("ph", label=label))
        run.steps.extend(new_steps)

    def _dosing_finish(self, run):
        run.open = False
        self.log.info("{title} fertig: {reagent:.3f} mL Reagenz + {water:.3f} mL Wasser in den Reaktor.",
                      title=run.title, reagent=run.dosed_ml, water=run.flushed_ml)
        self._dosing_emit({"dosing_step": "fertig", "dosing_addition": "fertig", DOSING_OBSERVABLE: "finished"})

    def _dosing_close(self, run, outcome, message):
        """Gemeinsames Ende fuer Fehler und Abbruch: Timer weg, Warnung zum Schlauchinhalt.
        Die Pumpe wird hier bewusst NICHT selbst gestoppt: das macht der Abschaltpfad des Geraets
        (stop() -> final_commands, dringend, mit Wiederholung bis zur Bestaetigung). Ein eigener
        Stoppbefehl unmittelbar davor liegt noch unbeantwortet auf der Leitung, wenn die Abschaltserie
        rausgeht - die Antworten werden dann vertauscht zugeordnet (Dummy-Lauf 06.11.2026:
        AlreadyCalledError im Protokoll, Verbindung zur Pumpe weg).
          - Abbruch: stop() ruft direkt danach super().stop().
          - Fehler:  der Error-Zustand laesst das Experiment scheitern, das ruft stop() aller Geraete
                     im selben Reaktor-Durchlauf (Experiment.update -> Failed.enter)."""
        run.open = False
        self._dosing_cancel_call(run, "timer")
        self._dosing_cancel_call(run, "watchdog")
        if run.pump_running:
            self.log.warn("{title}: Pumpe laeuft noch - der Abschaltpfad stoppt sie.", title=run.title)
            run.pump_running = False
        if run.reagent_port is not None:
            self.log.error("{title}: im Schlauch steht noch Reagenz von Port {port} - vor dem naechsten Ansatz "
                           "spuelen (Routine spuelen).", title=run.title, port=run.reagent_port)
        self._dosing_emit({"dosing_step": message, "dosing_flow_ml_min": 0.0, DOSING_OBSERVABLE: outcome})

    def _dosing_fail(self, run, reason):
        if not run.open:
            return
        message = reason.getErrorMessage() if hasattr(reason, "getErrorMessage") else str(reason)
        self.log.error("{title} FEHLGESCHLAGEN nach {reagent:.3f} mL Reagenz + {water:.3f} mL Wasser: {err}",
                       title=run.title, reagent=run.dosed_ml, water=run.flushed_ml, err=message)
        self._dosing_close(run, "failed", f"FEHLER: {message}")
        # Error-Zustand -> das Experiment geht nach Failed und schaltet alle Geraete ab (Experiment.update).
        self.state = devicestate.Error

    def _dosing_cancel(self, reason):
        run = self._dosing
        if run is None or not run.open:
            return
        self.log.warn("{title} abgebrochen ({reason}) nach {reagent:.3f} mL Reagenz + {water:.3f} mL Wasser.",
                      title=run.title, reason=reason, reagent=run.dosed_ml, water=run.flushed_ml)
        self._dosing_close(run, "cancelled", f"abgebrochen ({reason})")

    def stop(self):
        # Experimentende / "Stop Experiments": eine laufende Zugabe abbrechen, dann der normale
        # Abschaltpfad des Pumpentreibers (final_commands = Pumpe stopp).
        self._dosing_cancel("stop")
        return super().stop()
