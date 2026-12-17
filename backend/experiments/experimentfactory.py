import ast
import operator
from collections import defaultdict
from twisted.internet import defer

from backend.conditions.conditions import DevicesWaitingCondition
from .experiment import Experiment, Subexperiment, Failed
from backend.conditions.conditionfactory import ConditionFactory

from .helpers_exceptions import ParameterError


_RECHENZEICHEN = {ast.Add: operator.add, ast.Sub: operator.sub, ast.Mult: operator.mul, ast.Div: operator.truediv}


def rechnen(ausdruck: str) -> float:
    """Rechenausdruck aus der Config ausrechnen (17.12.2026, Post-Handling: Mengen und Zeiten aus dem Zielvolumen).
    Erlaubt sind nur Zahlen, + - * / und Klammern - kein eval. Ergebnis auf 4 Nachkommastellen gerundet."""
    def wert(knoten):
        if isinstance(knoten, ast.Constant) and isinstance(knoten.value, (int, float)) and not isinstance(knoten.value, bool):
            return float(knoten.value)
        if isinstance(knoten, ast.BinOp) and type(knoten.op) in _RECHENZEICHEN:
            return _RECHENZEICHEN[type(knoten.op)](wert(knoten.left), wert(knoten.right))
        if isinstance(knoten, ast.UnaryOp) and isinstance(knoten.op, (ast.USub, ast.UAdd)):
            return -wert(knoten.operand) if isinstance(knoten.op, ast.USub) else wert(knoten.operand)
        raise ParameterError(f"Rechenausdruck {ausdruck!r}: nur Zahlen, + - * / und Klammern sind erlaubt.")
    try:
        return round(wert(ast.parse(ausdruck.strip(), mode="eval").body), 4)
    except (SyntaxError, ZeroDivisionError) as exc:
        raise ParameterError(f"Rechenausdruck {ausdruck!r} laesst sich nicht ausrechnen: {exc}")


class ExperimentFactory:
    def __init__(self, setup, experimentconfig: dict, experiment_name: str):
        self.setup = setup
        self.experiment_name = experiment_name
        self.commandconfig = []
        self.experiment_parameter_details = experimentconfig["parameters"] or {}
        self.experiment_observable_details = experimentconfig["observables"] or []
        self.stopcondition_parameters = experimentconfig["stopconditions"] or []
        self.condition_parameters = experimentconfig["conditions"] or {}
        # 01.12.2026: optionaler Block `aufzeichnung:` der Routine (verdichtete Messwerte fuer lange Laeufe)
        # 17.12.2026: Block `aufzeichnung:` ganz oben in der Config = Standard fuer ALLE Routinen; der Block einer
        # Routine ueberschreibt ihn Eintrag fuer Eintrag (takt_s: 0 = diese Routine schreibt jeden Messwert).
        standard = getattr(setup, "config", None)
        standard = standard.get("aufzeichnung") if isinstance(standard, dict) else None
        eigen = experimentconfig.get("aufzeichnung")
        self.aufzeichnung = {**(standard if isinstance(standard, dict) else {}),
                             **(eigen if isinstance(eigen, dict) else {})} or None
        # 17.12.2026: `teilschritt_plots: true` - das Monitoring zeigt je Teilschritt der Kette nur dessen Kurven
        self.teilschritt_plots = bool(experimentconfig.get("teilschritt_plots", False))

        self.devices_and_channels = {}

        commandconfig = experimentconfig["commands"]
        # collecting all devices and channels
        for i, command_or_subexp in enumerate(commandconfig):
            if len(command_or_subexp) == 4:
                devicename = command_or_subexp[0]
                if devicename not in self.devices_and_channels.keys():
                    self.devices_and_channels[devicename] = self.setup.devices_and_channels[devicename]
            else:
                other_experimentfactory = self.setup.experimentfactories[command_or_subexp[0]]
                for details in other_experimentfactory.experiment_observable_details:
                    if details not in self.experiment_observable_details:
                        self.experiment_observable_details.append(details)
                for devicename, device in other_experimentfactory.devices_and_channels.items():
                    if device not in self.devices_and_channels.values():
                        self.devices_and_channels[devicename] = device

        # 27.10.2026: Geraete, die nur unter observables stehen (z.B. die GC-Ventile in kolbe_elektrolyse_3x -
        # der microGC stellt sie selbst), bekamen keine Updates in values.json/Bericht des Laufs, weil nur
        # Befehlsgeraete abonniert wurden. Sie werden jetzt mitbeobachtet, aber NICHT gestoppt/abgewartet.
        self.observed_only_devices = {}
        for details in self.experiment_observable_details:
            devicename = details[0]
            if devicename not in self.devices_and_channels and devicename not in self.observed_only_devices:
                self.observed_only_devices[devicename] = self.setup.devices_and_channels[devicename]

        # then get commandconfig ready
        for command_or_subexp in commandconfig:
            if len(command_or_subexp) == 4:
                device = self.devices_and_channels[command_or_subexp[0]]
                method = getattr(device, command_or_subexp[1])
                self.commandconfig.append((method, command_or_subexp[2], command_or_subexp[3]))
            else:
                command_or_subexp[0] = self.setup.experimentfactories[command_or_subexp[0]]
                self.commandconfig.append(command_or_subexp)

    def _make_all_devices_wait(self, condition_title):
        condition = DevicesWaitingCondition(condition_title, list(self.setup.current_experiment.devices_and_channels.values()))
        waitcommands = []
        for device in self.setup.current_experiment.devices_and_channels.values():
            waitcommands.append(device.wait(condition))
        return waitcommands

    def _parse_value(self, value, conditionfactory, **values):
        new_value = value
        if isinstance(value, str):
            try:
                parameters = self.condition_parameters[value]
            except KeyError:
                new_value = value.format(**values)
                # 17.12.2026: "= {zielvolumen} * 0.1" -> erst die Parameter einsetzen, dann ausrechnen
                if new_value.startswith("="):
                    new_value = rechnen(new_value[1:].replace(",", "."))
            else:
                new_value = conditionfactory.get_condition(value, *parameters, **values)
        return new_value

    def get_stop_conditions(self, conditionfactory, **values):
        return [conditionfactory.get_condition(parameters[0], *parameters, **values) for parameters in self.stopcondition_parameters]

    def _get_experiment_parameters(self, experiment_id: str, **values):
        commandlist = []
        conditionfactory = ConditionFactory(self.setup)
        stopconditions = self.get_stop_conditions(conditionfactory, **values)
        parameters = {}
        subexperiments = []
        factory_counters = defaultdict(int)
        if len(values) == len(self.experiment_parameter_details):
            for key, value in values.items():
                parameters[key] = [value, self.experiment_parameter_details[key][1]]
        else:
            raise ParameterError(f"Given values do not match amount of parameters for {self.experiment_name}.")
        for command in self.commandconfig:
            new_args, new_kwargs = [], {}
            try:
                method, args, kwargs = command
            except ValueError:
                factory, kwargs = command
                factory_counters[factory] += 1
                for key, value in kwargs.items():
                    new_kwargs[key] = self._parse_value(value, conditionfactory, **values)
                subexp = factory.get_subexperiment(f"{experiment_id}_{factory.experiment_name}_{factory_counters[factory]}", **new_kwargs)
                subexperiments.append(subexp)
                commandlist.append(subexp)
            else:
                for value in args:
                    new_args.append(self._parse_value(value, conditionfactory, **values))
                for key, value in kwargs.items():
                    new_kwargs[key] = self._parse_value(value, conditionfactory, **values)
                commandlist.append((method, new_args, new_kwargs))
        log_name = f"{self.experiment_name} {experiment_id}"
        return (self, commandlist, experiment_id, self.devices_and_channels, parameters, stopconditions, log_name,
                subexperiments, self.observed_only_devices)

    def get_experiment(self, experiment_id: str = None, **values) -> Experiment:
        return Experiment(*self._get_experiment_parameters(experiment_id, **values))
    
    def get_subexperiment(self, experiment_id: str, **values) -> Subexperiment:
        return Subexperiment(*self._get_experiment_parameters(experiment_id, **values))
