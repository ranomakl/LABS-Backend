from backend.devices.base import *
from abc import ABC, abstractmethod


class BaseDevice(ABC):
    kritisch = True      # faellt eine Pumpe aus, bricht der Versuch ab (devices/base.py, 11.12.2026)

    @abstractmethod
    def dispense(self, rate, volume, **kwargs): pass

    @abstractmethod
    def continuous_flow(self, rate, **kwargs): pass

    @abstractmethod
    def stop_pumping(self, **kwargs): pass
