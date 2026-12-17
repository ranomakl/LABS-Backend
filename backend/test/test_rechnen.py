# -*- test-case-name: backend.test.test_rechnen -*-
"""17.12.2026: Rechenausdruecke in der Config ("= {zielvolumen} * 0.1") und rate "max" der WT600."""
from twisted.trial import unittest

from backend.experiments.experimentfactory import ExperimentFactory, rechnen
from backend.experiments.helpers_exceptions import ParameterError
from backend.drivers import longer_wt600


class RechnenTests(unittest.TestCase):
    def test_grundrechenarten(self):
        self.assertEqual(rechnen("100 / 5 * 1.5"), 30.0)
        self.assertEqual(rechnen(" 100 * 1.2 / 5 * 1.1"), 26.4)
        self.assertEqual(rechnen("-(2 + 3) * 2"), -10.0)

    def test_nur_rechnen_erlaubt(self):
        for ausdruck in ("__import__('os')", "a * 2", "2 ** 8", "1 / 0", "2 *", "'x' * 3"):
            self.assertRaises(ParameterError, rechnen, ausdruck)

    def test_parse_value(self):
        factory = ExperimentFactory.__new__(ExperimentFactory)
        factory.condition_parameters = {}
        self.assertEqual(factory._parse_value("= {zielvolumen} * 0.1", None, zielvolumen="100"), 10.0)
        self.assertEqual(factory._parse_value("= {zielvolumen} * 0.1", None, zielvolumen="62,5"), 6.25)
        self.assertEqual(factory._parse_value("{zielvolumen}", None, zielvolumen="100"), "100")   # wie bisher
        self.assertEqual(factory._parse_value("-max", None, zielvolumen="100"), "-max")
        self.assertEqual(factory._parse_value(15, None), 15)


class MaxRateTests(unittest.TestCase):
    def test_max_ist_hoechstdrehzahl(self):
        device = longer_wt600.Device.__new__(longer_wt600.Device)
        device.tubing, device.tubing_table = "x", {"x": 0.5}
        self.assertEqual(device._rate("max"), 300.0)
        self.assertEqual(device._rate("-max"), -300.0)
        self.assertEqual(device._rate("-12.5"), -12.5)
        self.assertEqual(device._rate(40), 40.0)
