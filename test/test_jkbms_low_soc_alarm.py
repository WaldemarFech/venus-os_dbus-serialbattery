"""Offline regression tests for the upstream 6ca77c49c0 backport.

While ``SOC_CALCULATION`` owns the published SoC, the JK-BMS low-capacity
alarm must not raise the driver's low-SoC protection flag. With the setting
disabled the raw BMS alarm is preserved.
"""

import importlib
from pathlib import Path
import sys
from types import ModuleType


DRIVER = Path(__file__).resolve().parents[1] / "dbus-serialbattery"
sys.path.insert(0, str(DRIVER))
serial_stub = ModuleType("serial")
serial_stub.Serial = type("UnavailableSerialTransport", (), {})
sys.modules.setdefault("serial", serial_stub)
jkbms = importlib.import_module("bms.jkbms")


def driver():
    result = jkbms.Jkbms("synthetic", 9600, None)
    result.current = 0
    return result


def test_bms_low_soc_alarm_is_preserved_when_soc_calculation_is_disabled(monkeypatch):
    monkeypatch.setattr(jkbms, "SOC_CALCULATION", False)
    pack = driver()
    pack.to_protection_bits(0b1)  # bit 0 = low capacity alarm
    assert pack.protection.low_soc == 2


def test_bms_low_soc_alarm_is_suppressed_when_soc_calculation_is_enabled(monkeypatch):
    monkeypatch.setattr(jkbms, "SOC_CALCULATION", True)
    pack = driver()
    pack.to_protection_bits(0b1)
    assert not pack.protection.low_soc


def test_suppression_only_covers_low_soc(monkeypatch):
    monkeypatch.setattr(jkbms, "SOC_CALCULATION", True)
    pack = driver()
    pack.to_protection_bits(0b1001)  # bit 0 low capacity + bit 3 discharge undervoltage
    assert not pack.protection.low_soc
    assert pack.protection.low_voltage == 2
