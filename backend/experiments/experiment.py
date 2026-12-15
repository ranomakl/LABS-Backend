from typing import Callable, Optional
from collections import defaultdict
from datetime import date
from pathlib import Path
import json
import subprocess
import sys
import time

from twisted.logger import FilteringLogObserver, LogLevelFilterPredicate, LogLevel, jsonFileLogObserver, globalLogPublisher, Logger, textFileLogObserver
from twisted.internet import defer, reactor
from twisted.internet.task import LoopingCall
import os

from backend.helpers_exceptions import StateMachineMixIn, IObserver, BaseObservable
from backend.conditions.conditions import DevicesWaitingCondition, DevicesStateEqualsCondition
from backend.devices import devicestate
from .experimentstates import *
from .aufzeichnung import Aufzeichnung


class Experiment(StateMachineMixIn, BaseObservable, IObserver):
    callLater = reactor.callLater   # Klassenattribut, damit Tests eine task.Clock einsetzen koennen

    def __init__(self, factory, commands: list[tuple[Callable, list, dict]], experiment_id: str, devices_and_channels: dict, parameters: dict, stopconditions: list, log_name: str, subexperiments: list,
                 observed_only_devices: Optional[dict] = None):
        self.id = experiment_id
        self.factory = factory
        self.observable_details = factory.experiment_observable_details
        self.parameters = parameters
        self.deferred_fail = defer.Deferred().addCallback(self.set_state, Failed)
        self.stopcondition_deferreds = defaultdict(list)
        for condition in stopconditions:
            self.stopcondition_deferreds[condition].append(self.deferred_fail)
        self.starting_time: Optional[float] = None
        self.finishing_time: Optional[float] = None
        self.log_name = log_name
        self.log = Logger(namespace=self.log_name)
        self.json_log_observer = None
        self.text_log_observer = None
        self._log_path = None
        self.devices_and_channels = devices_and_channels
        # 27.10.2026: nur beobachtete Geraete (observables ohne eigenen Befehl, z.B. GC-Ventile) - werden
        # abonniert und aufgezeichnet, aber nicht gestoppt/abgewartet (s. ExperimentFactory).
        self.observed_only_devices = dict(observed_only_devices or {})
        self.observed_devices = {**self.devices_and_channels, **self.observed_only_devices}
        self._device_to_name = {device: devicename for devicename, device in self.observed_devices.items()}
        self.observed_updates = {devicename: defaultdict(list) for devicename in self.observed_devices.keys()}
        # 01.12.2026: verdichtete Aufzeichnung fuer lange Laeufe - Block `aufzeichnung:` im Eintrag der
        # Routine (s. aufzeichnung.py). Routinen ohne den Block zeichnen wie bisher jeden Messwert auf.
        self.aufzeichnung = Aufzeichnung(self.observed_updates, getattr(factory, "aufzeichnung", None))
        self._zwischenspeichern = None    # LoopingCall, s. start_log_observer
        self._log_gedrosselt = False
        super().__init__(initial_stateclass=Waiting)
        # 11.12.2026: nicht kritische Geraete (device.kritisch False), die in diesem Lauf ausgefallen sind
        # (Geraet -> Name). Bleibt bis zum Laufende - auch wenn sich das Geraet wiederverbindet: seine Befehle
        # sind verloren, es wird am Ende nicht mehr abgewartet. `ausfaelle` steht in lauf.json.
        self.ausgefallen = {}
        self.ausfaelle = []
        self._ende = None           # Deferred "alle Geraete beim letzten Befehl", s. _run_command
        self._ende_offen = set()
        self._ende_condition = None
        self._wiederaufnahme_geplant = set()
        self.commands = commands
        self.subexperiments = subexperiments
        self.command_index = 0
        self._stop_condition = None   # Bedingung aus _stop_devices, s. finish_experiment
        self.deferred_success = defer.Deferred()
        for exp in subexperiments:
            exp.superexperiment = self

    @property
    def log_path(self):
        if self._log_path is None:
            today = date.today()
            log_path = Path(f"logs/{today.year}/{today.month}/{today.day}/{self.id}")
            log_path.mkdir(parents=True, exist_ok=True)
            self.log.info("setting self._log_path")
            self._log_path = log_path
        return self._log_path

    def start_log_observer(self):
        # 01.12.2026 Langzeitlauf: Routine mit aufzeichnung.log_level (z.B. warn) schreibt waehrend des Laufs
        # nur noch ab dieser Stufe - im Lauf-Ordner und in backend_stdout.log / logs/log.json. Die Zeilen des
        # Experiments und des Setups bleiben auf info. Dazu values.json alle N Minuten zwischenspeichern.
        setup = self.factory.setup
        lauf_level = self.aufzeichnung.einstellung["log_level"]
        filter_predicate = LogLevelFilterPredicate(defaultLogLevel=LogLevel.levelWithName(lauf_level or setup.config["log_level"]))
        if lauf_level:
            bleiben = (self.log_name, "Experimental Setup")
            for namespace in bleiben:
                filter_predicate.setLogLevelForNamespace(namespace, LogLevel.info)
            self.log.info("Langzeitlauf: ab jetzt bis zum Laufende nur noch Logzeilen ab '{stufe}' "
                          "(Lauf-Ordner, backend_stdout.log, logs/log.json).", stufe=lauf_level)
            if hasattr(setup, "set_log_level"):
                setup.set_log_level(lauf_level, bleiben)
                self._log_gedrosselt = True
        minuten = self.aufzeichnung.einstellung["zwischenspeichern_min"]
        if minuten > 0 and getattr(self, "superexperiment", None) is None:
            self._zwischenspeichern = LoopingCall(self._save_observed_updates, zwischenstand=True)
            self._zwischenspeichern.start(60.0 * minuten, now=False).addErrback(
                lambda failure: self.log.error("Zwischenspeichern beendet: {err}", err=failure.getErrorMessage()))

        json_log_file = self.log_path / "log.json"
        json_observer = jsonFileLogObserver(json_log_file.open("w"))
        self.json_log_observer = FilteringLogObserver(json_observer, [filter_predicate])
        globalLogPublisher.addObserver(self.json_log_observer)

        text_log_file = self.log_path / "log.txt"
        text_observer = textFileLogObserver(text_log_file.open("w"))
        self.text_log_observer = FilteringLogObserver(text_observer, [filter_predicate])
        globalLogPublisher.addObserver(self.text_log_observer)

    def _save_observed_updates(self, zwischenstand=False):
        """values.json schreiben. zwischenstand=True (alle zwischenspeichern_min): Stand bis jetzt, ueber eine
        .tmp-Datei und Umbenennen, damit nie eine halbe values.json liegt; Fehler nur melden."""
        values_file = self.log_path / "values.json"
        if zwischenstand:
            try:
                tmp = self.log_path / "values.json.tmp"
                with tmp.open("w") as file:
                    json.dump(self.observed_updates, file)
                os.replace(tmp, values_file)
            except (OSError, TypeError, ValueError) as error:
                self.log.warn("values.json konnte nicht zwischengespeichert werden: {error}", error=error)
            return
        self.aufzeichnung.abschliessen()
        with values_file.open("w") as file:
            json.dump(self.observed_updates, file)

    def write_report(self):
        """HTML-Bericht (bericht.html im Lauf-Ordner) und Tagesbericht automatisch nach jedem Lauf
        erzeugen - ueber tools/auswertung.py als eigenen Prozess, damit der Reactor nicht blockiert.
        Nur fuer Hauptexperimente (Subexperimente haben keinen eigenen Bericht)."""
        if getattr(self, "superexperiment", None) is not None:
            return
        skript = Path(__file__).resolve().parents[2] / "tools" / "auswertung.py"
        if not skript.exists():
            return
        try:
            subprocess.Popen([sys.executable, str(skript), self.id, "--html"],
                             stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
            subprocess.Popen([sys.executable, str(skript), "--html", "--tag", date.today().isoformat()],
                             stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
            self.log.info("Bericht wird erzeugt: {pfad}/bericht.html", pfad=str(self.log_path))
        except OSError as error:
            self.log.warn("Bericht konnte nicht gestartet werden: {error}", error=error)

    def save_run_info(self):
        """Schreibt lauf.json neben values.json: Experimenttyp, Parameter (Wert + Einheit), deklarierte
        Observablen (Geraet, Name, Typ, Einheit), Start/Ende und Endzustand. values.json allein enthaelt
        davon nichts - fuer die Auswertung im Nachhinein (tools/auswertung.py) ist das aber noetig.
        Wird beim Start (Running.enter) und am Ende (finish_experiment) geschrieben, damit auch ein
        abgestuerzter Lauf wenigstens Typ und Parameter hinterlaesst."""
        info = {
            "experiment_id": self.id,
            "experiment_type": getattr(self.factory, "experiment_name", None),
            "parameters": {name: {"value": value[0], "unit": value[1]} if isinstance(value, (list, tuple)) and len(value) == 2
                           else {"value": value, "unit": None}
                           for name, value in (self.parameters or {}).items()},
            "observables": [list(obs) for obs in (self.observable_details or [])],
            "devices": list(self.devices_and_channels.keys()),
            "starting_time": self.starting_time,
            "finishing_time": self.finishing_time,
            "final_state": self.state.__name__ if self.finishing_time else None,
            # 11.12.2026: nicht kritische Geraete, die im Lauf ausgefallen sind (Versuch lief weiter)
            "ausfaelle": self.ausfaelle,
            # 01.12.2026: wie values.json aufgezeichnet wurde (tools/auswertung.py richtet CSV/Bericht danach)
            "aufzeichnung": self.aufzeichnung.einstellung if self.aufzeichnung.aktiv else None,
        }
        try:
            with (self.log_path / "lauf.json").open("w") as file:
                json.dump(info, file, indent=1, default=str)
        except (OSError, TypeError, ValueError) as error:
            self.log.warn("lauf.json konnte nicht geschrieben werden: {error}", error=error)

    def _stop_log_observer(self):
        globalLogPublisher.removeObserver(self.json_log_observer)
        globalLogPublisher.removeObserver(self.text_log_observer)

    def finish_experiment(self):
        if self._zwischenspeichern is not None and self._zwischenspeichern.running:
            self._zwischenspeichern.stop()
        if self._log_gedrosselt:
            self.factory.setup.set_log_level(None)   # zurueck auf log_level der config
            self._log_gedrosselt = False
        self._stop_log_observer()
        self._save_observed_updates()
        self.save_run_info()
        self.write_report()
        for condition, deferreds in self.stopcondition_deferreds.items():
            for deferred in deferreds:
                self.factory.setup.conditionhandler.remove_deferred_for_condition(deferred, condition)
        # 13.10.2026: Nach "Stop Experiments" (Failed/Stopped.enter) laeuft finish_experiment sofort, die
        # Geraete gehen auf Ready, bevor ihre Abschaltserie bestaetigt ist - die Bedingung "Devices
        # stopped by ..." aus _stop_devices wird dann nie erfuellt und blieb im ConditionHandler liegen.
        # Beim naechsten regulaeren Laufende feuerte sie anstelle der eigenen Bedingung des neuen Laufs,
        # der blieb fuer immer Running (Versuch 26175, 13.10. 15:47). Deshalb hier aufraeumen.
        if self._stop_condition is not None:
            if self.factory.setup.conditionhandler.remove_condition(self._stop_condition):
                self.log.info("Removed pending stop condition {cond}", cond=self._stop_condition)
            self._stop_condition = None
        for device in self.devices_and_channels.values():
            device.state = devicestate.Ready
            device.unsubscribe(self)
        for device in self.observed_only_devices.values():
            device.unsubscribe(self)

    # ---- nicht kritische Geraete (11.12.2026) ------------------------------------------------------------
    _AUSFALL = (devicestate.Error, devicestate.Shutdown)

    def _ist_ausgefallen(self, device) -> bool:
        """True fuer ein nicht kritisches Geraet, das in diesem Lauf ausgefallen ist (auch wenn es vor dem
        Start schon im Error-Zustand war und deshalb kein Update kam)."""
        if device in self.ausgefallen:
            return True
        if not getattr(device, "kritisch", True) and getattr(device, "state", None) in self._AUSFALL:
            self._ausfall_merken(device, device.state.__name__)
            return True
        return False

    def _ausfall_merken(self, device, zustand: str):
        if device in self.ausgefallen:
            return
        name = self._device_to_name.get(device, getattr(device, "log_name", str(device)))
        self.ausgefallen[device] = name
        self.ausfaelle.append({"geraet": name, "zustand": zustand, "zeit": time.time()})
        self.log.warn("GERAET AUSGEFALLEN: {name} ist im Zustand {zustand}. Es ist nicht kritisch (kritisch sind "
                      "Pumpen und Stromquellen) - der Versuch laeuft OHNE dieses Geraet weiter; seine restlichen "
                      "Befehle und Messwerte dieses Laufs entfallen.", name=name, zustand=zustand)

    def _wiederaufnehmen(self, device):
        """15.12.2026 (Vorgabe): Ein nicht kritisches Geraet, das im Lauf ausgefallen war, ist wieder Ready
        (Wiederverbindung oder devicestate.Error._recover). Es wird wieder benutzt: seine bisherigen Befehle
        dieses Versuchs laufen noch einmal in derselben Reihenfolge (Sollwerte, Messung starten, Messplan ...),
        angepasst durch device.wiederaufnahme() - Zeiten um die vergangene Zeit gekuerzt, Einmaliges wie das
        Nullen eines Zaehlers ausgelassen. Danach zaehlt das Geraet wieder ganz normal mit, auch am Laufende."""
        self._wiederaufnahme_geplant.discard(device)
        if device not in self.ausgefallen or not isinstance(self.stateobject, Running):
            return
        if getattr(device, "state", None) is not devicestate.Ready:
            return      # inzwischen wieder ausgefallen oder noch nicht so weit - das naechste Ready meldet sich
        name = self.ausgefallen.pop(device)
        jetzt = time.time()
        for eintrag in reversed(self.ausfaelle):
            if eintrag["geraet"] == name and "wieder_da" not in eintrag:
                eintrag["wieder_da"] = jetzt
                break
        elapsed = jetzt - (self.starting_time or jetzt)
        befehle = [command for command in self.commands[:self.command_index]
                   if isinstance(command, tuple) and getattr(command[0], "__self__", None) is device]
        self.log.warn("GERAET WIEDER DA: {name} antwortet wieder und wird weiter benutzt - {n} Befehl(e) dieses "
                      "Versuchs werden wiederholt ({t:.1f} min nach dem Start).", name=name, n=len(befehle),
                      t=elapsed / 60.0)
        anpassen = getattr(device, "wiederaufnahme", None)
        for function, args, kwargs in befehle:
            befehl = getattr(function, "__name__", str(function))
            try:
                angepasst = anpassen(befehl, args, kwargs, elapsed) if anpassen else (args, kwargs)
                if angepasst is None:
                    self.log.info("Wiederaufnahme {name}: {befehl} entfaellt (einmalig oder Zeit schon um).",
                                  name=name, befehl=befehl)
                    continue
                function(*angepasst[0], **angepasst[1])
            except Exception as error:  # noqa: BLE001
                self.log.warn("Wiederaufnahme {name}: {befehl} gescheitert: {error}", name=name, befehl=befehl,
                              error=error)
                if self._ist_ausgefallen(device):
                    return      # schon wieder weg - der naechste Versuch kommt mit dem naechsten Ready
        if self._ende is not None and not self._ende.called:
            # Der Versuch wartet schon auf sein Ende: das Geraet bekommt seinen Wartebefehl neu und wird wieder
            # abgewartet (z.B. die GC-Abschlussmessung).
            self._ende_offen.add(device)
            device.wait(self._ende_condition).deferred_result.addBoth(self._ende_erreicht, device)

    def _ende_erreicht(self, result, device):
        self._ende_offen.discard(device)
        self._ende_pruefen()
        return result

    def _ende_pruefen(self):
        """Feuert das Laufende, sobald kein nicht ausgefallenes Geraet mehr auf seinen Wartebefehl wartet."""
        if self._ende is None or self._ende.called:
            return
        if all(device in self.ausgefallen for device in self._ende_offen):
            self._ende.callback(None)

    def _stop_devices(self, result):
        aktive = [device for device in self.devices_and_channels.values() if not self._ist_ausgefallen(device)]
        condition = DevicesStateEqualsCondition(f"Devices stopped by {self.log_name}", self.devices_and_channels.values(),
                                                devicestate.Stopped, ausgenommen=self._ist_ausgefallen)
        self._stop_condition = condition
        for name, device in self.devices_and_channels.items():
            # 08.10.2026: Ein Geraet, dessen stop() eine Ausnahme wirft (z.B. Error-Zustand), darf nicht
            # verhindern, dass die UEBRIGEN Geraete abgeschaltet werden (Dummy-Test: MFC warf, Pumpe lief weiter).
            try:
                deferred = device.stop()
            except Exception as error:  # noqa: BLE001
                self.log.error("Stopping device {name} raised: {error}", name=name, error=error)
            else:
                # 12.10.2026: Scheitert die Abschaltserie (Geraet antwortet nicht), landet der Fehler sonst als
                # "Unhandled error in Deferred" irgendwann spaeter im Log. Hier klar benennen; die Wiederholung
                # uebernimmt der Error-Zustand des Geraets (devicestate.Error).
                deferred.addErrback(lambda failure, name=name: self.log.error(
                    "Shutdown commands for {name} NOT confirmed: {err}", name=name, err=failure.getErrorMessage()))
        if not aktive:
            # Alle Geraete des Laufs sind (nicht kritisch) ausgefallen: niemand meldet mehr "Stopped", die
            # Bedingung wuerde nie geprueft. Die Abschaltbefehle oben sind trotzdem verschickt.
            self._stop_condition = None
            return defer.succeed(None)
        return self.factory.setup.conditionhandler.add_condition(condition)

    def stop(self):
        return self._stop_devices(None)

    def _commands_finished(self, result):
        return self._stop_devices(result)
    
    def _run_command(self):
        try:
            function, args, kwargs = self.commands[self.command_index]
        except TypeError:
            experiment = self.commands[self.command_index]
            self.command_index += 1
            experiment.execute().addCallback(lambda _: self._run_command())
        except IndexError:
            condition = DevicesWaitingCondition(f"Devices reached last command of {self.log_name}", list(self.devices_and_channels.values()),
                                                ausgenommen=self._ist_ausgefallen)
            # ausgefallene, nicht kritische Geraete nehmen keinen Wartebefehl mehr an und werden nicht abgewartet
            # Der Versuch ist zu Ende, wenn der Wartebefehl jedes NICHT ausgefallenen Geraets durch ist
            # (_ende_pruefen). Vorher DeferredList ueber alle: der Wartebefehl eines ausgefallenen Geraets wird
            # mit dessen Befehlsschlange verworfen und meldet sich nie - der Versuch hing dann fuer immer.
            experiment_done = self._ende = defer.Deferred()
            self._ende_condition = condition
            self._ende_offen = set()
            for device in list(self.devices_and_channels.values()):
                if self._ist_ausgefallen(device):
                    continue
                self._ende_offen.add(device)
                device.wait(condition).deferred_result.addBoth(self._ende_erreicht, device)
            self._ende_pruefen()
            experiment_done.addCallback(self._commands_finished)
            experiment_done.addCallback(self.set_state, Finished)
            experiment_done.addCallback(self.deferred_success.callback)
        else:
            try:
                function(*args, **kwargs)
            except Exception as error:  # noqa: BLE001
                # 11.12.2026: Befehl an ein nicht kritisches Geraet, das ausgefallen ist (Error/Shutdown nimmt
                # keine Befehle an) -> ueberspringen, der Versuch laeuft weiter. Alles andere wie bisher.
                device = getattr(function, "__self__", None)
                if device is None or not self._ist_ausgefallen(device):
                    raise
                self.log.warn("Befehl {befehl} an das ausgefallene Geraet {name} uebersprungen: {error}",
                              befehl=getattr(function, "__name__", function), name=self.ausgefallen[device], error=error)
            self.command_index += 1
            self._run_command()
        

    def execute(self):
        self.state = Running
        for condition in self.stopcondition_deferreds.keys():
            self.factory.setup.conditionhandler.add_condition(condition, self.deferred_fail)
        self._run_command()
        return self.deferred_success.addCallback(lambda _: Finished)

    def update(self, observable, observable_key, updated_value, timestamp):
        self.aufzeichnung.eintragen(self._device_to_name[observable], observable_key, updated_value, timestamp)
        # 12.10.2026: auch "Shutdown". Ein Geraet, das waehrend des Laufs die Verbindung verliert oder
        # heruntergefahren wird, muss das Experiment beenden (uebrige Geraete abschalten, Messwerte
        # sichern) - vorher lief das Experiment in dem Fall einfach weiter.
        # 11.12.2026 (Vorgabe): nur KRITISCHE Geraete (Pumpen, Stromquellen; device.kritisch) beenden den
        # Versuch. Faellt ein anderes Geraet aus (microGC, Bronkhorst, Liquiline ...), laeuft der Versuch ohne
        # es weiter: Warnung im Log, Eintrag `ausfaelle` in lauf.json, am Ende wird es nicht mehr abgewartet.
        if (observable_key == "state" and updated_value == "Ready" and observable in self.ausgefallen
                and observable not in self._wiederaufnahme_geplant and isinstance(self.stateobject, Running)):
            # ausgefallenes, nicht kritisches Geraet ist wieder da -> wieder benutzen. Nicht mitten in der
            # Zustandsmeldung des Geraets Befehle schicken, sondern im naechsten Reaktor-Durchlauf.
            self._wiederaufnahme_geplant.add(observable)
            self.callLater(0, self._wiederaufnehmen, observable)
            return
        if observable_key == "state" and updated_value in ("Error", "Shutdown"):
            if getattr(observable, "kritisch", True):
                self.state = Failed
                return
            neu = observable not in self.ausgefallen
            self._ausfall_merken(observable, updated_value)
            if not neu or not isinstance(self.stateobject, Running):
                return
            if (getattr(self, "superexperiment", None) is None and self.devices_and_channels
                    and all(device in self.ausgefallen for device in self.devices_and_channels.values())):
                self.log.error("Alle Geraete dieses Versuchs sind ausgefallen - Abbruch.")
                self.state = Failed
                return
            # Wartet der Versuch schon auf sein Ende (alle Geraete beim letzten Befehl), hing er bisher an
            # diesem Geraet: Bedingungen mit dem Geraet jetzt neu pruefen.
            self.factory.setup.conditionhandler.update(observable, observable_key, updated_value, timestamp)
            self._ende_pruefen()


class Subexperiment(Experiment):
    def __init__(self, *args, **kwargs):
        self.superexperiment = None  # Set by superexperiment after initialization
        super().__init__(*args, **kwargs)

    @property
    def log_path(self):
        if self._log_path is None:
            log_path = self.superexperiment.log_path / self.id
            log_path.mkdir(parents=True, exist_ok=True)
            self._log_path = log_path
        return self._log_path
    
    def _commands_finished(self, result):
        return result