# Treiber fuer Bronkhorst EL-FLOW Prestige FG-201CV (Massenflussmessgeraet/-regler),
# angebunden ueber RS485/USB-Seriell, Protokoll FLOW-BUS/ProPar ASCII.
# Quelle: docs/handbuch_bronkhorst.pdf, Abschnitte 3.3-3.9 (3.9.1-3.9.4 enthalten die
# vollstaendigen, byte-genauen Beispiel-Frames, gegen die dieser Treiber verifiziert ist).
# HINWEIS: Abschnitt 3.10 ("Beispiele - ProPar verbessertes Binaerprotokoll") behandelt ein
# ANDERES, binaeres Protokoll und ist fuer diesen Treiber NICHT relevant.
#
# AENDERUNGSHISTORIE (grob):
# 1. Platzhalter-Frames mit NotImplementedError-Sperre.
# 2. Frame = Knoten+Befehl+Prozess(plain)+Parameter(plain)+Daten angenommen - falsch, siehe 3.
# 3. Nutzer-Handbuchzeile (Setpoint) zeigte: Parameterbyte ist (Typ<<5)|Parameternummer, nicht
#    die reine Parameternummer -> korrigiert, Setpoint-Schreiben danach byte-exakt bestaetigt.
# 4. DIESE Fassung, nach Lesen von Abschnitt 3.7-3.9 des Handbuchs: zwei weitere, bis dahin
#    unentdeckte Fehler behoben:
#    a) Lesebefehle (Befehl 04) brauchen ZWEI Prozess/Parameter-Byte-Paare: ein "Echo/Index"-Paar
#       (wird vom Geraet unveraendert in die Antwort kopiert, zur Korrelation bei mehreren
#       gleichzeitigen Anfragen) UND das eigentliche Prozess/Parameter-Paar. Alle drei
#       Handbuchbeispiele (Setpoint/Messwert/Zaehler lesen) nutzen durchgaengig einen FESTEN
#       Echo-Index von 1, unabhaengig von der tatsaechlichen Parameternummer (bei "Messwert",
#       FBnr=0, wird trotzdem Index=1 verwendet) - siehe READ_ECHO_INDEX unten.
#    b) Die Antwort auf einen Lesebefehl beginnt NICHT direkt mit dem Wert nach der Node-Adresse,
#       sondern: Node + Befehl(02) + geechotes Prozess/Parameter-Paar + erst dann der Wert.
#       c) Die Antwort auf einen Schreibbefehl (Setpoint) ist keine "stille" Bestaetigung, sondern
#       eine echte Statusmeldung (Node + 00 + Status + Index). Bisher wurde das mit einem
#       SuccessParser/replies_commands=False vorgetaeuscht ("NO RESULT") - jetzt wird die
#       Statusmeldung real geparst und bei Status != 0 als Fehler behandelt.
#    Der Float-Typ-Code fuer den Counter ist jetzt durch Abschnitt 3.4.2 (Parametertypen-Tabelle)
#    UND das Zaehlerwert-Beispiel (3.9.4) bestaetigt: TYPE_FLOAT = 2 (Byte 0x40), Big-Endian.
#    read_counter() ist deshalb nicht mehr gesperrt.
# 5. Schreibzugriff am Geraet verifiziert (SET_SETPOINT auf 0, Antwort :0403000005 = Status 00).
# 6. 08.10.2026 - EINSATZ ALS GASZAEHLER (fachlich bestaetigt): Das Geraet sitzt am
#    Reaktorausgang und zaehlt nur. Das Ventil muss IMMER offen sein, sonst ist der Gasweg
#    versperrt (Druckaufbau). Deshalb setzen initial_commands()/final_commands() den Setpoint
#    jetzt auf 100 % (open_valve) statt auf 0 wie bis August. stop_flow() (Ventil zu) gibt es
#    weiter, wird aber nirgends mehr automatisch aufgerufen. set_setpoint() startet auch kein
#    Polling mehr von selbst - das macht start_measuring() im Experiment.
#    Neu: reset_counter() (Prozess 115, Parameter 8, Wert 1 = Zaehlerwert nullen, Handbuch
#    "Reset"), READ_SETPOINT zum Rueckpruefen, measure_for_minutes() als zeitlich begrenzter
#    Zaehlschritt fuer Experimente.
# 7. 22.12.2026 - MESSBEREICH KOMMT VOM GERAET: beim Verbinden liest der Treiber Capacity100%
#    (Prozess 1, Parameter 13, Float) und Capacity unit (Prozess 1, Parameter 31, String) und
#    rechnet daraus max_flow_ml_min. Anlass: die Bronkhorst werden zwischen den Messstaenden
#    getauscht, die FTDI-Adapter bleiben am Pi - die Adresse sagt also nichts ueber das Geraet,
#    und mit dem falschen Messbereich in der Config stimmen Anzeige und Sollwert nicht (20 statt
#    50 mln/min: Anzeige 40 % des echten Flusses, Spuelrate real das 2,5-Fache).
#    max_flow_ml_min in der Config ist damit nicht mehr noetig. Steht es noch da, gilt trotzdem
#    der Wert des Geraets; weicht er ab, steht eine Warnung im Log. Die Lese-Frames sind die aus
#    tools/lese_mfc.py, an beiden Geraeten bestaetigt (50 "mln/min", 20000 "uln/min").
#
# Frameformat WRITE (Befehl 01, Abschnitt 3.7):
#   ":" LEN NODE "01" PROZESS PARAMETER WERT "\r\n"
# Frameformat READ-Anfrage (Befehl 04, Abschnitt 3.8):
#   ":" LEN NODE "04" ECHO_PROZESS ECHO_PARAMETER PROZESS PARAMETER "\r\n"
# Frameformat READ-Antwort (Abschnitt 3.8, wird als Befehl "02" gesendet):
#   ":" LEN NODE "02" ECHO_PROZESS ECHO_PARAMETER WERT "\r\n"
# Frameformat WRITE-Antwort/Statusmeldung (Abschnitt 3.6):
#   ":" "04" NODE "00" STATUS INDEX "\r\n"    (STATUS=00 -> kein Fehler)
# Alle Bytes als 2 Hex-Zeichen. LEN = Byte-Anzahl NACH dem Laengenbyte selbst.
# Prozessbyte = c ppppppp (c=Verkettungsbit, hier immer 0, p=Prozessnummer, 7 Bit)
# Parameterbyte = c tt ppppp (c=Verkettungsbit, tt=Typ (2 Bit), p=Parameternummer, 5 Bit)
#
# VERIFIZIERT byte-genau gegen docs/handbuch_bronkhorst.pdf, Abschnitte 3.9.1-3.9.4:
#   Setpoint schreiben (50%): :06030101213E80  (3.9.1)
#   Setpoint lesen (Anfrage): :06030401210121  (3.9.2)
#   Messwert lesen (Anfrage): :06030401210120  (3.9.3)
#   Zaehler lesen (Anfrage):  :06030468416841  (3.9.4)

from .mfc_base import BaseDevice, SinglechannelBaseDevice, CommandParameterFactory
from backend.commands.parser import ParserParameterFactory, REParser
import re
import struct


CMD_WRITE = "01"
CMD_READ = "04"

TYPE_CHAR = 0     # 1 Byte, 0...255
TYPE_UINT16 = 1   # 2 Byte, 0...65535 ("integer" im Handbuch) - verifiziert (3.9.1-3.9.3)
TYPE_FLOAT = 2    # 4 Byte, IEEE754 Big-Endian - verifiziert (3.4.2 Parametertypen-Tabelle + 3.9.4)
TYPE_STRING = 3   # variable Laenge

READ_ECHO_INDEX = 1  # konstanter Korrelationsindex fuer Lesebefehle, siehe Kommentar oben

# Capacity unit des Geraets -> Faktor nach mLn/min. Nur Normvolumen-Einheiten: eine andere Einheit
# (z.B. Standardbedingungen "mls/min" oder Masse "g/h") wird NICHT stillschweigend umgerechnet,
# sondern als Fehler gemeldet (s. Device._messbereich_uebernehmen).
CAPACITY_UNIT_TO_ML_MIN = {
    "uln/min": 0.001,
    "mln/min": 1.0,
    "ln/min": 1000.0,
    "mln/h": 1.0 / 60,
    "ln/h": 1000.0 / 60,
}


def _pack_parameter_byte(data_type: int, parameter: int) -> int:
    """FLOW-BUS-Parameterbyte: c(1 Bit, hier immer 0) + Typ(2 Bit) + Parameternummer(5 Bit).
    Generisch fuer weitere Parameter nutzbar - einfach mit neuem (type, parameter) aufrufen."""
    return ((data_type & 0x3) << 5) | (parameter & 0x1F)


def _rw_pair(process: int, data_type: int, parameter: int) -> str:
    """Ein Prozess/Parameter-Byte-Paar (4 Hex-Zeichen), Baustein fuer WRITE- und READ-Frames.
    Generisch fuer weitere Parameter nutzbar."""
    return f"{process & 0x7F:02X}{_pack_parameter_byte(data_type, parameter):02X}"


def _hex_to_int16(hexvalue: str) -> int:
    return int(hexvalue, 16)


def _hex_to_float32(hexvalue: str) -> float:
    return struct.unpack(">f", bytes.fromhex(hexvalue))[0]  # Big-Endian, verifiziert (3.9.4)


def _hex_to_string(hexvalue: str) -> str:
    """Stringantwort: ein Laengenbyte (00 = bis zum Nullzeichen), dann die Zeichen, dann 00.
    Am Geraet beobachtet (tools/lese_mfc.py): 00 6D6C6E2F6D696E 00 -> "mln/min"."""
    return bytes.fromhex(hexvalue)[1:].split(b"\x00")[0].decode("ascii", "replace").strip()


class Device(BaseDevice, SinglechannelBaseDevice):
    delimiter = "\r\n"
    serial_parameters = {"baudrate": 38400}  # am Geraet verifiziert (bei 187500 keine Antwort)
    command_parameter_factory = CommandParameterFactory(command_execution_time=.1)
    replies_commands = True  # alle Befehle bekommen jetzt eine echte Antwort (s. Historie oben)
    log_name = "Bronkhorst EL-FLOW Prestige FG-201CV"

    PROCESS_SETPOINT, PARAMETER_SETPOINT, TYPE_SETPOINT = 1, 1, TYPE_UINT16
    PROCESS_MEASURE, PARAMETER_MEASURE, TYPE_MEASURE = 1, 0, TYPE_UINT16
    PROCESS_COUNTER, PARAMETER_COUNTER, TYPE_COUNTER = 104, 1, TYPE_FLOAT
    PROCESS_RESET, PARAMETER_RESET, TYPE_RESET = 115, 8, TYPE_CHAR   # Handbuch "reset", Wert 1 = Zaehler nullen
    RESET_VALUE_COUNTER = 1
    PROCESS_CAPACITY, PARAMETER_CAPACITY, TYPE_CAPACITY = 1, 13, TYPE_FLOAT          # Capacity100%
    PROCESS_CAPACITY_UNIT, PARAMETER_CAPACITY_UNIT, TYPE_CAPACITY_UNIT = 1, 31, TYPE_STRING
    MESSBEREICH_TOLERANZ = 0.005   # Config und Geraet gelten als gleich, wenn sie um hoechstens 0,5 % abweichen

    commands = {
        "SET_SETPOINT": [
            f"{CMD_WRITE}{_rw_pair(PROCESS_SETPOINT, TYPE_SETPOINT, PARAMETER_SETPOINT)}",
            ParserParameterFactory(parserclass=REParser,
                                    pattern=r":(?P<len>[0-9A-F]{2})(?P<node>[0-9A-F]{2})00"
                                            r"(?P<status>[0-9A-F]{2})(?P<statusindex>[0-9A-F]{2})",
                                    expected_values={"status": "00"}),
        ],
        "RESET_COUNTER": [
            f"{CMD_WRITE}{_rw_pair(PROCESS_RESET, TYPE_RESET, PARAMETER_RESET)}",
            ParserParameterFactory(parserclass=REParser,
                                    pattern=r":(?P<len>[0-9A-F]{2})(?P<node>[0-9A-F]{2})00"
                                            r"(?P<status>[0-9A-F]{2})(?P<statusindex>[0-9A-F]{2})",
                                    expected_values={"status": "00"}),
        ],
        "READ_SETPOINT": [
            f"{CMD_READ}{_rw_pair(PROCESS_SETPOINT, TYPE_SETPOINT, READ_ECHO_INDEX)}"
            f"{_rw_pair(PROCESS_SETPOINT, TYPE_SETPOINT, PARAMETER_SETPOINT)}",
            r":(?P<len>[0-9A-F]{2})(?P<node>[0-9A-F]{2})02[0-9A-F]{4}(?P<setpoint_raw>[0-9A-F]{4})",
        ],
        "READ_MEASURE": [
            f"{CMD_READ}{_rw_pair(PROCESS_MEASURE, TYPE_MEASURE, READ_ECHO_INDEX)}"
            f"{_rw_pair(PROCESS_MEASURE, TYPE_MEASURE, PARAMETER_MEASURE)}",
            r":(?P<len>[0-9A-F]{2})(?P<node>[0-9A-F]{2})02[0-9A-F]{4}(?P<measure_raw>[0-9A-F]{4})",
        ],
        "READ_CAPACITY": [
            f"{CMD_READ}{_rw_pair(PROCESS_CAPACITY, TYPE_CAPACITY, READ_ECHO_INDEX)}"
            f"{_rw_pair(PROCESS_CAPACITY, TYPE_CAPACITY, PARAMETER_CAPACITY)}",
            r":(?P<len>[0-9A-F]{2})(?P<node>[0-9A-F]{2})02[0-9A-F]{4}(?P<capacity_raw>[0-9A-F]{8})",
        ],
        "READ_CAPACITY_UNIT": [
            # das "00" am Ende ist die Stringlaenge der Anfrage: 0 = bis zum Nullzeichen (Handbuch 3.8)
            f"{CMD_READ}{_rw_pair(PROCESS_CAPACITY_UNIT, TYPE_CAPACITY_UNIT, READ_ECHO_INDEX)}"
            f"{_rw_pair(PROCESS_CAPACITY_UNIT, TYPE_CAPACITY_UNIT, PARAMETER_CAPACITY_UNIT)}00",
            r":(?P<len>[0-9A-F]{2})(?P<node>[0-9A-F]{2})02[0-9A-F]{4}(?P<capacity_unit_raw>(?:[0-9A-F]{2})+)",
        ],
        "READ_COUNTER": [
            f"{CMD_READ}{_rw_pair(PROCESS_COUNTER, TYPE_COUNTER, READ_ECHO_INDEX)}"
            f"{_rw_pair(PROCESS_COUNTER, TYPE_COUNTER, PARAMETER_COUNTER)}",
            r":(?P<len>[0-9A-F]{2})(?P<node>[0-9A-F]{2})02[0-9A-F]{4}(?P<counter_raw>[0-9A-F]{8})",
        ],
    }

    def __init__(self, address, *args, node: str = "80", max_flow_ml_min: float = None, **kwargs):
        """
        :param node: FLOW-BUS-Knotenadresse des Geraets (aus config.yml, 2 Hex-Zeichen, z.B. "03")
        :param max_flow_ml_min: NICHT MEHR NOETIG (22.12.2026): der Messbereichsendwert in mL/min wird
                                 beim Verbinden aus dem Geraet gelesen (initial_commands). Ein Wert aus
                                 der Config gilt nur, bis das Geraet geantwortet hat, und dient danach
                                 als Vergleich (Warnung im Log, wenn er abweicht). Kein Vorgabewert:
                                 ohne Antwort des Geraets und ohne Config-Wert gibt es keinen Messbereich.
        """
        self.node = node
        self.config_max_flow_ml_min = None if max_flow_ml_min is None else float(max_flow_ml_min)
        self.max_flow_ml_min = self.config_max_flow_ml_min
        self._capacity = None        # Capacity100% in der Einheit des Geraets
        self._capacity_unit = None   # z.B. "mln/min", "uln/min"
        self._ohne_messbereich_gemeldet = False
        super().__init__(address, *args, **kwargs)
        self._flow_measuring = None
        self._counter_measuring = None

    def cmd_string(self, command_parameters: CommandParameterFactory) -> str:
        data = ""
        if "value" in command_parameters.command_values:
            data = f"{command_parameters.command_values['value']:04X}"       # UINT16 (Setpoint)
        elif "value_char" in command_parameters.command_values:
            data = f"{command_parameters.command_values['value_char']:02X}"  # CHAR (Reset)
        body = f"{self.node}{command_parameters.commandstring}{data}"
        length = f"{len(body) // 2:02X}"
        return f":{length}{body}"

    # 15.12.2026: nach einem Ausfall im Lauf den Zaehler NICHT noch einmal nullen - das bis dahin gezaehlte
    # Gasvolumen steht im Geraet und soll erhalten bleiben (Experiment._wiederaufnehmen).
    NICHT_WIEDERHOLEN = ("reset_counter",)

    def initial_commands(self):
        # GASZAEHLER-BETRIEB (s. Punkt 6 oben): Ventil beim Verbinden ganz oeffnen und den Setpoint
        # zur Kontrolle zuruecklesen (Observable 'setpoint'). Der Setpoint ist im Geraet gespeichert
        # und ueberlebt Stromausfall/Absturz - mit 100 % ist das hier erwuenscht: auch ohne Backend
        # bleibt der Gasweg offen.
        # 22.12.2026: danach den Messbereich aus dem Geraet lesen - VOR dem Setpoint-Ruecklesen, das
        # ihn fuer die Umrechnung braucht. Laeuft bei jedem Verbinden, also auch nach einem Geraetetausch
        # mit Wiederverbindung. open_valve() braucht den Messbereich nicht (100 % = Rohwert 32000).
        self.open_valve()
        self.read_capacity()
        self.read_setpoint()

    def final_commands(self):
        # Beim Beenden ebenfalls offen lassen - Gasweg darf nie versperrt werden.
        self.open_valve()

    def handle_event(self, match: re.Match) -> None:
        pass

    def update_observables(self, observables: dict, timestamp: float = None):
        # Der gemeinsame Unterbau (backend/devices/base.py) reicht nach jedem geparsten Frame die
        # Regex-Rohgruppen hierher durch. Wie beim Joy-IT-Netzteil (joyit_dpm86.py) werden sie
        # zentral in physikalische Observables uebersetzt - dadurch aktualisiert auch
        # repeated_query() (ohne Callback am Einzelbefehl) die Observables 'flow' und 'counter'.
        if "capacity_raw" in observables:
            self._capacity = _hex_to_float32(observables["capacity_raw"])
            observables = self._messbereich_uebernehmen()
        elif "capacity_unit_raw" in observables:
            self._capacity_unit = _hex_to_string(observables["capacity_unit_raw"])
            observables = self._messbereich_uebernehmen()
        elif "measure_raw" in observables or "setpoint_raw" in observables:
            name, key = ("flow", "measure_raw") if "measure_raw" in observables else ("setpoint", "setpoint_raw")
            if self.max_flow_ml_min is None:
                # Ohne Messbereich gibt es keinen Wert in mL/min - lieber keine Anzeige als eine falsche.
                if not self._ohne_messbereich_gemeldet:
                    self._ohne_messbereich_gemeldet = True
                    self.log.error("MESSBEREICH UNBEKANNT ({address}): '{name}' kann nicht in mL/min "
                                   "umgerechnet werden und wird nicht angezeigt.", address=self.full_address, name=name)
                observables = {}
            else:
                raw = _hex_to_int16(observables[key])
                observables = {name: self._percent_to_ml_min(raw / 32000 * 100)}
        elif "counter_raw" in observables:
            observables = {"counter": _hex_to_float32(observables["counter_raw"])}
        else:
            # Statusmeldungen (SET_SETPOINT) und sonstige Rohgruppen sind keine Observables.
            observables = {key: value for key, value in observables.items()
                           if key not in ("len", "node", "status", "statusindex")}
        if observables:
            if timestamp is None:
                super().update_observables(observables)
            else:
                super().update_observables(observables, timestamp)

    def read_capacity(self):
        """Messbereich aus dem Geraet lesen: Capacity100% und Capacity unit. Sind beide da, setzt
        update_observables() daraus max_flow_ml_min (Observable 'max_flow' in mL/min)."""
        self.query("READ_CAPACITY")
        return self.query("READ_CAPACITY_UNIT")

    def _messbereich_uebernehmen(self) -> dict:
        """Aus Capacity100% und Capacity unit den Messbereich in mL/min bilden, sobald beides gelesen ist.
        Rueckgabe: die Observables dazu ({} solange noch ein Teil fehlt oder der Wert unbrauchbar ist)."""
        if self._capacity is None or self._capacity_unit is None:
            return {}
        capacity, unit = self._capacity, self._capacity_unit
        self._capacity = self._capacity_unit = None        # beim naechsten Verbinden wieder beide Teile abwarten
        factor = CAPACITY_UNIT_TO_ML_MIN.get(unit.lower())
        if factor is None or not (capacity == capacity and 0 < capacity < float("inf")):
            # Kein stiller Ersatzwert: der bisherige Messbereich bleibt (Config-Wert oder gar keiner).
            self.log.error("MESSBEREICH NICHT ERKANNT ({address}): Geraet meldet Capacity100% = {capacity} "
                           "'{unit}'. Bekannte Einheiten: {known}. Es gilt weiter {current}.",
                           address=self.full_address, capacity=capacity, unit=unit,
                           known=", ".join(CAPACITY_UNIT_TO_ML_MIN),
                           current="kein Messbereich" if self.max_flow_ml_min is None
                           else f"{self.max_flow_ml_min} mL/min")
            return {}
        max_flow = round(capacity * factor, 6)
        config = self.config_max_flow_ml_min
        if config is not None and abs(config - max_flow) > self.MESSBEREICH_TOLERANZ * max_flow:
            self.log.warn("MESSBEREICH: Geraet an {address} meldet {device} mL/min, in der Config steht "
                          "max_flow_ml_min {config}. Es gilt der Wert des Geraets (Geraet getauscht?). "
                          "Die Zeile max_flow_ml_min kann aus der Config entfernt werden.",
                          address=self.full_address, device=max_flow, config=config)
        elif max_flow != self.max_flow_ml_min:
            self.log.info("Messbereich von {address}: {device} mL/min (Geraet: {capacity} {unit})",
                          address=self.full_address, device=max_flow, capacity=capacity, unit=unit)
        self.max_flow_ml_min = max_flow
        self._ohne_messbereich_gemeldet = False
        return {"max_flow": max_flow}

    def start_measuring(self, interval: float = 1.0, condition=None):
        """Fluss und Zaehler periodisch abfragen (Observables 'flow'/'counter'; Vorlage:
        joyit_dpm86.start_measuring_output()). Wird von set_setpoint(>0) automatisch gestartet,
        kann aber auch als Experimentbefehl aufgerufen werden (z.B. Basislinie ohne Setpoint)."""
        self._flow_measuring = self.repeated_query("READ_MEASURE", interval, condition, inter_command_time=.001)
        self._counter_measuring = self.repeated_query("READ_COUNTER", interval, condition, inter_command_time=.001)

    def stop_measuring(self):
        try:
            self._flow_measuring.stop_running()
            self._counter_measuring.stop_running()
        except AttributeError:
            pass
        else:
            self._flow_measuring = None
            self._counter_measuring = None

    def _percent_to_ml_min(self, percent: float) -> float:
        return percent / 100 * self.max_flow_ml_min

    def _ml_min_to_raw(self, flow_ml_min: float) -> int:
        # float(): config.yml uebergibt Parameter als String ("{flow}"-Substitution), analog zu
        # allen anderen Treibern in diesem Repo (z.B. pump_base-Treiber via dispense(rate=...)).
        flow_ml_min = float(flow_ml_min)
        if self.max_flow_ml_min is None:
            raise ValueError(f"Bronkhorst {self.full_address}: Messbereich unbekannt (das Geraet hat Capacity100% / "
                             f"Capacity unit nicht geliefert, und in der Config steht kein max_flow_ml_min) - "
                             f"ein Sollwert in mL/min laesst sich nicht umrechnen.")
        percent = max(0.0, min(100.0, flow_ml_min / self.max_flow_ml_min * 100))
        return round(percent / 100 * 32000)

    def set_setpoint(self, flow_ml_min: float):
        """Setpoint in mL/min setzen (wird intern in 0-32000 = 0-100% des Messbereichs umgerechnet).
        Die Geraeteantwort (Statusmeldung) wird geprueft; Status != 0 fuehrt zu einem Retry/Fehler.
        Startet KEIN Polling mehr (seit 08.10., Zaehlerbetrieb) - dafuer start_measuring()."""
        raw_value = self._ml_min_to_raw(flow_ml_min)
        return self.write("SET_SETPOINT", command_values={"value": raw_value})

    def open_valve(self, **kwargs):
        """Ventil ganz auf (Setpoint 100 % = max_flow_ml_min). Normalzustand im Zaehlerbetrieb."""
        return self.write("SET_SETPOINT", command_values={"value": 32000}, **kwargs)

    def read_setpoint(self):
        """Setpoint zurücklesen -> Observable 'setpoint' in mL/min (Kontrolle: Messbereichsendwert = Ventil ganz auf)."""
        return self.query("READ_SETPOINT")

    def reset_counter(self, **kwargs):
        """Zaehler (Totalizer) auf 0 setzen: Parameter 'Reset' (Prozess 115, Parameter 8) = 1
        ('reset counter value, no mode change', Handbuch Parametertabelle). Danach wird der Zaehler
        einmal gelesen, damit die Observable 'counter' sofort den neuen Stand zeigt."""
        cmd = self.write("RESET_COUNTER", command_values={"value_char": self.RESET_VALUE_COUNTER}, **kwargs)
        self.read_counter()
        return cmd

    def measure_for_minutes(self, minutes: float, interval: float = 1.0):
        """Zeitlich begrenzter Zaehlschritt fuer Experimente (z.B. N2-Spuelung): Fluss und Zaehler
        'minutes' Minuten lang jede Sekunde lesen, Geraet ist solange Busy (haelt das Experiment am
        Laufen), danach endet das Polling. Das Ventil wird dabei NICHT angefasst."""
        from backend.conditions.conditions import TimeCondition
        self.start_measuring(interval)
        self.busy(TimeCondition("Zaehlschritt beendet", 60 * float(minutes)))
        self.stop_measuring_queued()

    def stop_measuring_queued(self, **kwargs):
        """stop_measuring() als Befehl in der Geraetequeue, d.h. erst NACH vorher eingereihten
        Warte-/Busy-Befehlen. Umgesetzt als Setpoint-Rücklesen mit Callback (ein harmloser Lesebefehl)."""
        cmd = self.read_setpoint()
        cmd.deferred_execution.addCallback(lambda result: (self.stop_measuring(), result)[1])
        return cmd

    def measure_flow(self):
        """Momentanen Messwert abfragen, Ergebnis in mL/min ueber die 'flow' Observable
        (Umrechnung zentral in update_observables(), damit auch repeated_query sie durchlaeuft)."""
        return self.query("READ_MEASURE")

    def read_counter(self):
        """Counter/Totalizer abfragen (IEEE754-Float, Big-Endian, Einheit laut Geraetekonfiguration),
        Ergebnis ueber die 'counter' Observable (Umrechnung zentral in update_observables())."""
        return self.query("READ_COUNTER")

    def stop_flow(self):
        """Ventil ZU (Setpoint 0). Nur noch auf ausdruecklichen Befehl (Experiment stop_mfc) -
        im Zaehlerbetrieb versperrt das den Gasweg! Wird nicht mehr automatisch aufgerufen."""
        self.stop_measuring()
        return self.set_setpoint(0)
