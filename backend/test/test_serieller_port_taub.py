# Regressionstests zum Vorfall 10.12.2026 (docs/usb_port_taub_10-12-2026.md): Ein serieller USB-Port, dessen
# Lesepfad im Kernel stillgelegt wurde ("urb stopped: -32"), schluckt alle Antworten, waehrend Schreiben weiter
# geht. Twisted meldet keinen Verbindungsverlust. Nach REOPEN_PORT_AFTER_TIMEOUTS Timeouts in Folge muss das
# Geraet den Port schliessen und neu oeffnen und den Befehl ueber den frischen Port wiederholen - ohne
# initial_commands, ohne Error-Zustand, ohne Experiment-Abbruch. Ohne Hardware, mit simulierter Uhr; der
# letzte Test nutzt einen echten Twisted-SerialPort an einem Pseudo-Terminal.
# Aufruf: .venv/bin/python -m twisted.trial backend.test.test_serieller_port_taub
import gc
import os
import select
from types import SimpleNamespace

from twisted.internet import task, defer, reactor
from twisted.trial import unittest

from backend.commands import commandstate
from backend.commands.parser import ParserParameterFactory, REParser
from backend.commands.results import Result
from backend.conditions import conditions as conditions_module
from backend.devices import devicestate
from backend.devices.base import SinglechannelBaseDevice, AbstractBaseDevice

START = ":01w10=0,,"
STOP = ":01w12=0,,"


class FakeTransport:
    """Spielt Twisteds SerialPort: write() schreibt zum Geraet, connectionLost() schliesst SYNCHRON und
    meldet es dem Protokoll (genau so macht es _posixserialport.SerialPort.connectionLost)."""
    def __init__(self, device, clock, answer):
        self.device, self.clock, self.answer = device, clock, answer     # answer None = tauber Port
        self.writes, self.closed, self.protocol = [], False, None

    def write(self, data):
        self.writes.append(data.decode().strip())
        if self.answer is not None:
            self.clock.callLater(0.05, self.device.receive, Result(self.answer))

    def connectionLost(self, reason):
        self.closed = True
        self.protocol.connectionLost(reason)


class FakeSerialDevice(SinglechannelBaseDevice):
    replies_commands = True
    log_name = "FakeSerialDevice"
    error_patterns = [r":01err"]
    commands = {"START": ["w10", ParserParameterFactory(parserclass=REParser, pattern=r":01ok")],
                "STOP": ["w12", ParserParameterFactory(parserclass=REParser, pattern=r":01ok")]}

    def cmd_string(self, p): return f":01{p.commandstring}=0,,"
    def initial_commands(self): self.write("STOP")
    def final_commands(self): self.write("STOP")
    def handle_event(self, m): pass


class Recorder:
    def __init__(self): self.updates = []
    def update(self, observable, key, value, timestamp): self.updates.append((key, value))
    def states(self): return [v for k, v in self.updates if k == "state"]


class TauberPortTest(unittest.TestCase):
    def setUp(self):
        self.clock = task.Clock()
        self.patch(commandstate.CommandState, "callLater", self.clock.callLater)
        self.patch(devicestate.DeviceState, "callLater", self.clock.callLater)
        self.patch(devicestate, "reactor", self.clock)
        self.patch(AbstractBaseDevice, "callLater", self.clock.callLater)
        self.patch(conditions_module, "reactor", self.clock)
        self.ports = []                      # alle je geoeffneten FakeTransports, in Reihenfolge
        self.answer_of_new_ports = ":01ok"   # was ein NEU geoeffneter Port antwortet (None = taub)

    def tearDown(self):
        del self.dev
        gc.collect()
        self.flushLoggedErrors()

    def make_device(self, address, first_port_answer):
        self.dev = FakeSerialDevice(address)
        self.recorder = Recorder()
        self.dev.subscribe(self.recorder)
        self.dev._open_serial_port = self.open_port          # statt SerialPort(): FakeTransport
        self.dev._state = devicestate.Ready(self.dev)
        answer, self.answer_of_new_ports = self.answer_of_new_ports, first_port_answer
        self.dev.protocol = self.open_port()
        self.answer_of_new_ports = answer
        return self.dev

    def open_port(self):
        protocol = self.dev.protocol_factory.buildProtocol(self.dev.address)
        protocol.factory = self.dev.protocol_factory
        transport = FakeTransport(self.dev, self.clock, self.answer_of_new_ports)
        transport.protocol = protocol
        protocol.makeConnection(transport)                   # connectionMade feuert factory.d_protocol
        self.ports.append(transport)
        return protocol

    def advance(self, seconds, step=0.1):
        for _ in range(int(round(seconds / step))):
            self.clock.advance(step)

    def test_tauber_port_wird_neu_geoeffnet_und_befehl_gelingt(self):
        """Der Laborfall: Port taub, Pumpenbefehl bleibt unbeantwortet. Nach dem 2. Timeout wird der Port neu
        geoeffnet, der 3. Versuch geht ueber den frischen Port und wird beantwortet. Kein Error, kein Reconnect."""
        self.make_device("/dev/ttyFAKE0", first_port_answer=None)
        cmd = self.dev.write("START")
        self.advance(2.6)                                      # 1. Timeout -> 2. Versuch, noch alter Port
        self.assertEqual(self.dev.port_reopen_count, 0)
        self.assertEqual(self.ports[0].writes, [START, START])
        self.advance(2.6)                                      # 2. Timeout -> Port neu -> 3. Versuch -> Antwort
        self.assertEqual(self.dev.port_reopen_count, 1)
        self.assertEqual(len(self.ports), 2)
        self.assertTrue(self.ports[0].closed, "alter Port muss geschlossen sein, bevor der neue oeffnet")
        self.assertEqual(self.ports[1].writes, [START], "der wiederholte Befehl muss ueber den NEUEN Port gehen")
        self.assertIs(self.dev.protocol, self.ports[1].protocol)
        self.advance(0.5)
        self.assertIs(cmd.state, commandstate.Success)
        self.assertIs(self.dev.state, devicestate.Ready)
        self.assertNotIn("Error", self.recorder.states())
        self.assertIsNone(self.dev._reconnect_call, "geplantes Schliessen darf keinen Reconnect ausloesen")
        self.assertEqual(self.ports[1].writes, [START], "keine initial_commands beim Neuoeffnen (STOP mitten im Lauf)")

    def test_neuer_port_auch_taub_fuehrt_wie_bisher_zu_error(self):
        """Geraet wirklich tot (Pumpe stromlos): genau EIN Neuoeffnen je Befehl, dann Fail -> Error wie vorher."""
        self.answer_of_new_ports = None
        self.make_device("/dev/ttyFAKE0", first_port_answer=None)
        cmd = self.dev.write("START")
        self.advance(11)
        self.assertEqual(self.dev.port_reopen_count, 1)
        self.assertEqual(len(self.ports), 2)
        self.assertEqual(self.ports[0].writes + self.ports[1].writes, [START] * 4, "4 Sendeversuche wie bisher")
        self.assertIs(cmd.state, commandstate.Fail)
        self.assertIs(self.dev.state, devicestate.Error)

    def test_fehlerantwort_des_geraets_oeffnet_den_port_nicht_neu(self):
        """Antwortet das Geraet (wenn auch mit Fehler), ist der Port in Ordnung: kein Neuoeffnen."""
        self.make_device("/dev/ttyFAKE0", first_port_answer=":01err")
        self.dev.write("START")
        self.advance(5)
        self.assertEqual(self.dev.port_reopen_count, 0)
        self.assertEqual(len(self.ports), 1)
        self.assertIs(self.dev.state, devicestate.Error)

    def test_tcp_geraet_unveraendert(self):
        """Bei TCP-Geraeten (Dummys, Knauer-Ventil, microGC) gibt es keinen Port zum Neuoeffnen."""
        self.make_device("127.0.0.1:1", first_port_answer=None)
        cmd = self.dev.write("START")
        self.advance(11)
        self.assertEqual(self.dev.port_reopen_count, 0)
        self.assertEqual(len(self.ports), 1)
        self.assertEqual(self.ports[0].writes, [START] * 4)
        self.assertIs(cmd.state, commandstate.Fail)
        self.assertIs(self.dev.state, devicestate.Error)

    def test_abschaltbefehl_in_commandseries_kommt_ueber_neuen_port_an(self):
        """device.stop() sendet die final_commands als CommandSeries (Abschaltpfad). Auch dort muss der taube
        Port erkannt und der Stoppbefehl ueber den neuen Port bestaetigt werden -> Stopped, nicht Error."""
        self.make_device("/dev/ttyFAKE0", first_port_answer=None)
        self.dev.stop().addErrback(lambda f: None)
        self.advance(5.5)
        self.assertEqual(self.dev.port_reopen_count, 1)
        self.assertEqual(self.ports[0].writes, [STOP, STOP])
        self.assertEqual(self.ports[1].writes, [STOP])
        self.assertIs(self.dev.state, devicestate.Stopped)
        self.assertNotIn("Error", self.recorder.states())

    def test_neuoeffnen_scheitert_dann_echter_verbindungsverlust(self):
        """Geraetedatei weg (Adapter abgezogen, Twisted hat es noch nicht gemeldet): Neuoeffnen wirft ->
        alter Weg: Error + Reconnect-Schleife."""
        self.make_device("/dev/ttyFAKE0", first_port_answer=None)
        def open_fails():
            raise OSError("could not open port: No such file or directory")
        self.dev._open_serial_port = open_fails
        self.dev.connect = lambda: defer.Deferred()          # Reconnect im Test nicht wirklich ausfuehren
        cmd = self.dev.write("START")
        self.advance(5.2)
        self.assertEqual(self.dev.port_reopen_count, 0)
        self.assertIsNone(self.dev.protocol)
        self.assertIs(self.dev.state, devicestate.Error)
        self.assertTrue(self.dev._reconnect_call is not None and self.dev._reconnect_call.active())
        self.assertIs(cmd.state, commandstate.Fail, "ohne Verbindung darf der Befehl nicht ewig in Retry haengen")
        self.assertEqual(self.ports[0].writes, [START, START], "kein weiterer Sendeversuch ohne Verbindung")


class EchterSerialPortNeuOeffnenTest(unittest.TestCase):
    """Echter Twisted-SerialPort an einem Pseudo-Terminal: recover_serial_port() muss die alte Geraetedatei
    schliessen, eine neue oeffnen, Schreiben muss ueber die neue gehen, und das Geraet darf weder Error noch
    einen Reconnect sehen. Laeuft mit dem echten Reactor, Dauer unter 1 s."""
    @defer.inlineCallbacks
    def test_port_neu_oeffnen_am_pty(self):
        if not hasattr(os, "openpty"):
            raise unittest.SkipTest("kein PTY auf dieser Plattform")
        master, slave = os.openpty()
        path = os.ttyname(slave)
        dev = FakeSerialDevice(path)
        dev._state = devicestate.Ready(dev)
        old_protocol = dev.protocol = dev._open_serial_port()
        old_serial = old_protocol.transport._serial
        self.assertTrue(old_serial.is_open)
        try:
            ok = dev.recover_serial_port(SimpleNamespace(fail_count=2))
            self.assertTrue(ok)
            self.assertFalse(old_serial.is_open, "alte Geraetedatei muss geschlossen sein")
            self.assertIsNot(dev.protocol, old_protocol)
            self.assertEqual(dev.port_reopen_count, 1)
            self.assertIs(dev.state, devicestate.Ready)
            self.assertIsNone(dev._reconnect_call, "geplantes Schliessen darf keinen Reconnect ausloesen")
            dev.protocol.sendLine(b":01w10=0,,")
            yield task.deferLater(reactor, 0.2, lambda: None)
            readable, _, _ = select.select([master], [], [], 1.0)
            self.assertTrue(readable, "nichts ueber den neuen Port angekommen")
            self.assertIn(b":01w10=0,,", os.read(master, 100))
        finally:
            dev.protocol.replaced = True                       # Aufraeumen ohne connection_lost/Reconnect
            dev.protocol.transport.connectionLost(None)
            os.close(master)
            os.close(slave)
            self.flushLoggedErrors()
