import time
from abc import ABC, abstractmethod
from bisect import bisect_right
from collections import defaultdict

from twisted.python import failure


class WrongStateError(Exception):
    """Raised when some Action is not possible in current State."""


class UnexpectedInitArgumentsError(TypeError):
    """Raised when constructor arguments were not consumed by any class of the MRO, e.g. because
    config.yml contains a key that no device/driver accepts. Without this, such a key silently
    travels down the whole cooperative super().__init__() chain and only fails in object.__init__()
    with a message that names neither the key nor the class."""


class IObserver(ABC):
    @abstractmethod
    def update(self, observable, observable_key, updated_value, timestamp):
        raise NotImplementedError


class IObservable(ABC):
    observables: dict = None

    @abstractmethod
    def subscribe(self, observer: IObserver):
        raise NotImplementedError

    @abstractmethod
    def unsubscribe(self, observer: IObserver):
        raise NotImplementedError

    @abstractmethod
    def get_updates(
            self,
            variable_name: str,
            from_timestamp: float = None,
            to_timestamp: float = time.time()
    ) -> tuple[tuple[float, float | str | failure.Failure]]:
        raise NotImplementedError

    @abstractmethod
    def get_latest_update(self, variable_name: str) -> tuple[float, float | str | failure.Failure]:
        raise NotImplementedError


class IState(ABC):
    time_entered: float

    @abstractmethod
    def enter(self):
        raise NotImplementedError

    @abstractmethod
    def new_state(self, stateclass):
        raise NotImplementedError


def _zeitstempel(time_value_pair):
    return time_value_pair[0]


def ausduennen(updates: list, maximal: int) -> list:
    """Hoechstens ~maximal Punkte: jeder n-te, erster und letzter Punkt bleiben. Fuer die Kurven beim
    Oeffnen der Monitoring-Seite (01.12.2026); kurze Listen (z.B. GC-Messungen) bleiben vollstaendig."""
    if maximal <= 0 or len(updates) <= maximal:
        return updates
    schritt = -(-len(updates) // maximal)
    duenn = updates[::schritt]
    if duenn[-1] is not updates[-1]:
        duenn.append(updates[-1])
    return duenn


class BaseObservable(IObservable, ABC):
    def __init__(self, *args, **kwargs):
        self._subscribers = []
        self.observables: dict[str, list[tuple[float, float | str]]] = None
        self.reset_observables()
        # BaseObservable is the last link of the cooperative super().__init__() chain before object,
        # so anything still left here was accepted by nobody.
        try:
            super().__init__(*args, **kwargs)
        except TypeError as error:
            if not args and not kwargs:
                raise
            leftovers = ", ".join([repr(arg) for arg in args] + [f"{key}={value!r}" for key, value in kwargs.items()])
            raise UnexpectedInitArgumentsError(
                f"{self.__class__.__name__} was given arguments that no class in its MRO accepts: {leftovers}. "
                f"If this is a device, check its entry in config.yml for unknown keys."
            ) from error

    def subscribe(self, observer: IObserver):
        self._subscribers.append(observer)

    def unsubscribe(self, observer: IObserver):
        try:
            self._subscribers.remove(observer)
        except ValueError:
            pass

    def reset_observables(self):
        self.observables = defaultdict(list)

    def update_subscribers(self, observable_key, updated_value, timestamp):
        for subscriber in self._subscribers:
            subscriber.update(self, observable_key, updated_value, timestamp)

    def update_observables(self, observables: dict, timestamp: float = time.time()):
        for key, value in observables.items():
            self.observables[key].append((timestamp, value))
            self.update_subscribers(key, value, timestamp)

    def get_updates(
        self,
        variable_name: str,
        from_timestamp: float = None,
        to_timestamp: float = None
    ) -> list[tuple[float, float | str | failure.Failure]]:
            # 01.12.2026 (72-h-Lauf): Binaersuche statt Durchlauf der ganzen Liste. Die Reihen wachsen ueber
            # die Laufzeit des Backends (nach 72 h ~500.000 Punkte je Observable); das Monitoring fragt jede
            # Sekunde jede Observable ab und hielt damit den Reactor immer laenger an. Die Reihen sind
            # zeitlich aufsteigend (update_observables haengt an); Ergebnis wie vorher: from < t <= to.
            from_timestamp = from_timestamp or 0
            to_timestamp = to_timestamp or time.time()
            reihe = self.observables[variable_name]
            erster = bisect_right(reihe, from_timestamp, key=_zeitstempel)
            letzter = bisect_right(reihe, to_timestamp, key=_zeitstempel)
            return reihe[erster:letzter]

    def get_latest_update(self, variable_name: str) -> tuple[float, float | str | failure.Failure]:
        return self.observables[variable_name][-1]


class StateMachineMixIn:
    def __init__(self, *args, initial_stateclass=None, **kwargs):
        self._state = None if initial_stateclass is None else initial_stateclass(self)
        self.log.info(f"{self} was initialized with state: {self._state.__class__.__name__}")
        super().__init__(*args, **kwargs)

    def set_state(self, result, state: IState):
        """
        Convenience method to use in callbacks and reactor.callLater.
        :param result:
        :param state: Class of state to set.
        :return:
        """
        self.state = state
        return result

    @property
    def state(self):
        return type(self.stateobject)  # so we can use something like 'if self.state is devicestate.NotReady'

    @state.setter
    def state(self, state_or_stateclass):
        try:
            state = state_or_stateclass(self)
        except TypeError:
            state = state_or_stateclass
        self.stateobject.new_state(state)

    @property
    def stateobject(self) -> IState:
        return self._state

    @stateobject.setter
    def stateobject(self, state):
        self._state = state
        self.log.info(f"State of {self} changed to: {state.__class__.__name__}")
        self._state.time_entered = time.time()
        self._state.enter()
        if isinstance(self, IObservable):
            self.update_observables({"state": state.__class__.__name__})
