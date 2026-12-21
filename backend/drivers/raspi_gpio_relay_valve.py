"""
Driver for a single channel of a 16-channel, 12V relay module, wired to a Raspberry Pi's GPIO pins
via gpiozero, that switches one 3/2-way valve between its two flow paths "A" and "B".

One config.yml `devices:` entry == one relay channel == one GPIO pin == one valve. A 16-channel
board can host up to 16 such entries (each with its own `pin`), independent of each other.

----------------------------------------------------------------------------------------------
CRITICAL: signal inversion. Get this wrong and every valve using it flips to the wrong path -
in an electrosynthesis setup that can mean routing reagent/product into the wrong line.

VERIFIED (from a colleague's working code against this specific relay board model):

    from gpiozero import DigitalOutputDevice
    from time import sleep
    relais = DigitalOutputDevice(17)
    relais.off()   # Signal invertiert auf dem Relais-Board: off = Strom fliesst
    sleep(5)
    relais.on()    # zurueck in den Grundzustand

i.e. on THIS board, .off() energizes the relay (current flows) and .on() is the de-energized rest
state - the OPPOSITE of what the names "on"/"off" suggest. This driver exposes that as the
`inverted` config.yml flag and maps it onto gpiozero's own `active_high` parameter
(active_high = not inverted; verified against gpiozero 2.0.1 - see
backend/drivers/relay_3_2_valve_base.py:build_output_pin). A DIFFERENT relay board may switch the
"normal" way around - set `inverted: false` for that board. There is no safe default here: check
`inverted` against the physical board before running anything.

ASSUMPTION (not verified against the physical valve - confirm on the real Raspberry Pi setup
before relying on this for an actual experiment):
    - Position "B" is defined as the ENERGIZED relay state, "A" as DE-ENERGIZED/rest. This is a
      labeling convention chosen in this driver, matching a spring-return 3/2-way valve where "A"
      is the path taken with no power applied at all (so a power loss fails to "A").
    - GPIO pin numbers in config.yml are BCM numbers (gpiozero's default numbering scheme), not
      physical header pin numbers.
    - ~0.2s (`command_execution_time` below) covers real solenoid actuation time; override per
      device via config.yml's generic `command_parameters: {command_execution_time: ...}` if the
      real valve needs longer before the next command may run.
----------------------------------------------------------------------------------------------

No communication, no protocol, no feedback: this driver only ever sets a GPIO pin high or low in
this same process. It cannot read the real valve position back - `current_position`/the "position"
observable reflect only what this driver itself last commanded (see
backend/drivers/relay_3_2_valve_base.py:NoWireProtocol for how that's wired into the normal
AbstractBaseDevice command machinery so valve moves still sequence correctly with other commands).

Development without a Raspberry Pi (e.g. on Windows): set `simulate: true` on a device in
config.yml to use gpiozero's Mock pin factory instead of real GPIO hardware - see config.yml for
an example. Leave it unset/false for a real deployment; a real GPIO failure will then raise loudly
(gpiozero.exc.BadPinFactory) instead of silently pretending to switch a valve.
"""
from .relay_3_2_valve_base import (BaseDevice, SinglechannelBaseDevice, CommandParameterFactory, parser,
                                    normalize_position, build_output_pin, NoWireProtocol)
from backend.conditions.conditions import TimeCondition, ObservableEqualsValueCondition
from .auffangglaeser import Auffangglaeser
import re
import time


class Device(SinglechannelBaseDevice, BaseDevice):
    replies_commands = False
    log_name = "Raspi GPIO Relay Valve"
    # ASSUMPTION: see module docstring - adjust via config.yml's `command_parameters:` if needed.
    command_parameter_factory = CommandParameterFactory(command_execution_time=.2)
    parser_parameter_factory = parser.ParserParameterFactory(parserclass=parser.SuccessParser)
    delimiter = "\n"

    commands = {
        "SET_A": ["SET_A"],
        "SET_B": ["SET_B"],
    }

    def __init__(self, address, *args, pin: int, inverted: bool, safe_state: str, simulate: bool = False,
                 release_when_off: bool = False, auffangglaeser: bool = False, glaeser_datei: str = None,
                 **kwargs):
        """
        :param pin: BCM GPIO pin number this valve's relay is wired to. Required, no default -
            get this wrong and you switch the wrong valve.
        :param inverted: CRITICAL, no default - True if .off() energizes the relay on this board
            (see module docstring), False for a normal (non-inverted) board.
        :param safe_state: "A" or "B" - the position driven immediately on startup and on every
            stop()/shutdown(). No default: which position is actually safe is specific to how this
            valve is plumbed into the setup and must be chosen deliberately.
        :param simulate: True to use gpiozero's Mock pin factory (development without a Raspberry
            Pi) instead of real GPIO hardware. Defaults to False (real hardware).
        :param release_when_off: True fuer Low-Active-Platinen, deren Steuerseite an 5 V haengt, so dass
            der Pi mit 3,3 V High das Relais nicht ausbekommt (28.10.2026). Dann ist "aus" = Pin
            loslassen (Eingang) statt Pin high; "an" = Pin auf Masse. Verlangt inverted: true.
            Siehe relay_3_2_valve_base.ReleasingOutputPin und docs/relaisplatine_erklaerung_28-10-2026.txt.
        :param auffangglaeser: True = an diesem Ventil haengen zwei Auffangglaeser A und B, die abwechselnd
            benutzt werden (21.12.2026, backend/drivers/auffangglaeser.py). Schaltet naechstes_glas() und
            glas_getauscht() frei. Der Stand steht in `glaeser_datei` (Standard logs/auffangglaeser_<pin>.json).
        """
        super().__init__(address, *args, **kwargs)
        self.pin_number = int(pin)
        self.inverted = bool(inverted)
        self.safe_state = normalize_position(safe_state)
        self.simulate = bool(simulate)
        self.release_when_off = bool(release_when_off)
        self._pin = None
        self.current_position = None
        self.glaeser = None
        if auffangglaeser:
            self.glaeser = Auffangglaeser(glaeser_datei or f"logs/auffangglaeser_{self.pin_number}.json")
        self.glas_aktiv = None      # Glas, in das der laufende Versuch entleert (bis zum Ende der Routine)
        self.glas_wartet = None     # Glas, auf dessen Tausch das Post-Handling gerade wartet

    def get_connection_method(self):
        # There is no TCP/serial connection to detect from `address` - see module docstring.
        # Overriding this is what bypasses AbstractBaseDevice's IP-or-COMx address check entirely.
        return self._gpio_connect

    def _gpio_connect(self):
        self._pin = build_output_pin(self.pin_number, inverted=self.inverted,
                                      initial_position=self.safe_state, simulate=self.simulate,
                                      release_when_off=self.release_when_off)
        self.log.info(
            "GPIO pin {pin} claimed (inverted={inverted}, release_when_off={release}, simulate={simulate}), "
            "driven to safe state {safe_state!r}.",
            pin=self.pin_number, inverted=self.inverted, release=self.release_when_off, simulate=self.simulate,
            safe_state=self.safe_state,
        )
        return self.connection_done(NoWireProtocol(self))

    def shutdown(self):
        return super().shutdown().addBoth(self._release_pin)

    def _release_pin(self, result):
        if self._pin is not None:
            try:
                self._pin.close()
            except Exception:
                self.log.warn("Failed to cleanly release GPIO pin {pin}.", pin=self.pin_number)
            self._pin = None
        return result

    def cmd_string(self, command_parameters: CommandParameterFactory) -> str:
        return command_parameters.commandstring

    def initial_commands(self):
        self.set_position(self.safe_state)

    def final_commands(self):
        self.set_position(self.safe_state)
        self.glas_aktiv = None
        self.glas_wartet = None

    def handle_event(self, match: re.Match) -> None:
        pass

    def drive_pin(self, commandstring: str) -> None:
        """
        The only actual hardware action this driver performs. Called by
        NoWireProtocol.write_command in place of writing bytes to a wire.
        :param commandstring: "SET_A" or "SET_B" (see `commands` above).
        """
        position = commandstring.split("_", 1)[1]
        energize = (position == "B")  # ASSUMPTION: see module docstring.
        if energize:
            self._pin.on()
        else:
            self._pin.off()
        self.current_position = position
        self.update_observables({"position": position})
        self.log.info(
            "GPIO pin {pin} set for position {position} ({state}).",
            pin=self.pin_number, position=position, state="energized" if energize else "de-energized",
        )

    def set_position(self, position: str, **kwargs):
        position = normalize_position(position)
        return self.write(f"SET_{position}", **kwargs)

    def hold_position(self, position: str, minutes, **kwargs):
        """Position setzen und `minutes` Minuten HALTEN (Geraet ist solange Busy -> haelt das Experiment).
        Danach stellt das Experimentende das Ventil ueber final_commands auf safe_state.
        Grund (28.10.2026): test_ventil_z1-3 nur mit set_position endet sofort, das Experimentende stellt
        sofort wieder auf A - das Relais war nur einen Sekundenbruchteil an, am Geraet nicht pruefbar."""
        position = normalize_position(position)
        cmd = self.set_position(position, **kwargs)
        self.busy(TimeCondition(f"Ventil {minutes} min auf {position}", 60 * float(minutes)))
        return cmd

    # ---- Auffangglaeser (21.12.2026) -------------------------------------------------------------------------
    def glaeser_zustand(self):
        """Stand fuer das Frontend (station_overview) oder None, wenn hier keine Auffangglaeser haengen."""
        if self.glaeser is None:
            return None
        return {"A": self.glaeser.zustand["A"], "B": self.glaeser.zustand["B"],
                "naechstes": self.glaeser.naechstes, "aktiv": self.glas_aktiv, "wartet": self.glas_wartet}

    def _glas_noetig(self):
        if self.glaeser is None:
            raise ValueError(f"{self.log_name} Pin {self.pin_number}: in der Config steht kein auffangglaeser: true")
        return self.glaeser

    def _glas_melden(self, wert):
        # Zeitstempel ausdruecklich: der Standardwert von update_observables ist der Zeitpunkt des Backend-Starts
        self.update_observables({"glas": wert}, time.time())

    def naechstes_glas(self, **kwargs):
        """Ventil auf das Glas stellen, das dran ist, und es als benutzt vermerken. Ist dieses Glas noch voll,
        bleibt das Geraet Busy (die Routine wartet), bis glas_getauscht() den Tausch bestaetigt."""
        glaeser = self._glas_noetig()
        glas = glaeser.naechstes
        if glaeser.ist_frisch(glas):
            glaeser.benutzen(glas)
            self.glas_aktiv = glas
            self._glas_melden(glas)
            self.log.info("Auffangglas {glas} ist frisch - Ventil auf {glas}, danach ist Glas {anderes} dran.",
                          glas=glas, anderes=glaeser.naechstes)
            return self.set_position(glas, **kwargs)
        self.glas_wartet = glas
        self._glas_melden(f"wartet auf {glas}")
        self.log.warn("Auffangglas {glas} ist noch voll - das Post-Handling wartet, bis der Tausch bestaetigt ist.",
                      glas=glas)
        return self.busy(ObservableEqualsValueCondition(f"Auffangglas {glas} getauscht", self, "glas", glas))

    def glas_getauscht(self, glas: str):
        """Bestaetigung aus dem Frontend: `glas` wurde gegen ein leeres getauscht. Wartet das Post-Handling auf
        genau dieses Glas, stellt das Ventil sofort darauf und die Routine laeuft weiter."""
        glaeser = self._glas_noetig()
        glas = normalize_position(glas)
        if glas == self.glas_aktiv:
            raise ValueError(f"Glas {glas} wird gerade befuellt - erst nach dem Ende des Versuchs tauschen und bestaetigen.")
        glaeser.getauscht(glas)
        self.log.info("Auffangglas {glas} als getauscht bestaetigt.", glas=glas)
        if self.glas_wartet == glas:
            self.glas_wartet = None
            glaeser.benutzen(glas)
            self.glas_aktiv = glas
            self.drive_pin(f"SET_{glas}")       # sofort, nicht ueber die Befehlsschlange (das Geraet ist Busy)
            self._glas_melden(glas)             # erfuellt die Bedingung von naechstes_glas -> Routine laeuft weiter
        return self.glaeser_zustand()
