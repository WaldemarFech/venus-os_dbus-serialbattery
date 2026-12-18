"""Top-cell anchor invariants of the patched dbus-serialbattery battery.py.

The real class needs D-Bus and the BMS drivers, so the test extracts the anchor
method from battery.py (AST) and runs it against a minimal fake battery.
"""
import ast
import math
import pathlib
import types

import pytest

HERE = pathlib.Path(__file__).resolve().parent
DRIVER = HERE.parent / "dbus-serialbattery"
SOURCE = (DRIVER / "battery.py").read_text(encoding="utf-8")


def _load_anchor():
    tree = ast.parse(SOURCE)
    fn = next(node for node in ast.walk(tree)
              if isinstance(node, ast.FunctionDef) and node.name == "soc_calculate_top_cell_anchor")
    module = ast.Module(body=[fn], type_ignores=[])
    ast.fix_missing_locations(module)
    utils = types.SimpleNamespace(SOC_TOP_CELL_VOLTAGE=3.500, SWITCH_TO_FLOAT_CELL_VOLTAGE_DIFF=0.010)
    logger = types.SimpleNamespace(info=lambda *a, **k: None)
    namespace = {"math": math, "utils": utils, "logger": logger}
    exec(compile(module, str(DRIVER / "battery.py"), "exec"), namespace)
    return namespace["soc_calculate_top_cell_anchor"]


anchor = _load_anchor()


class FakeBattery:
    def __init__(self, capacity=300.0):
        self.capacity = capacity
        self.soc_calc_capacity_remain = capacity * 0.90
        self.soc_calc_reset_start_time = 123
        self.current_calc = 3.0
        self.cell_count = 4
        self.cells = [None] * 4
        self.soc_top_cell_voltages = None
        self.soc_top_cell_state = "armed"
        self.soc_top_cell_tail_since = None
        self.soc_top_cell_tail_last = None
        self.soc_top_cell_persist_pending = False
        self.soc_calc = None
        self.history = types.SimpleNamespace(exclude_values_to_calculate=[],
                                            timestamp_last_full_charge=None)


def _packet(battery, highest, now, spread=0.005):
    battery.soc_top_cell_voltages = (highest, highest - spread / 2, highest - spread, highest - spread / 3)
    anchor(battery, now)


def test_high_current_top_cell_snaps_to_99_and_never_to_100():
    b = FakeBattery()
    b.soc_calc_capacity_remain = 250.0
    b.current_calc = 100.0                      # 0.33 C: no tail at all
    _packet(b, 3.51, 0.0)
    assert b.soc_top_cell_state == "upper"
    assert b.soc_calc_capacity_remain == pytest.approx(b.capacity * 0.99)
    _packet(b, 3.51, 300.0)
    assert b.soc_calc_capacity_remain == pytest.approx(b.capacity * 0.99)


def test_full_only_after_sixty_seconds_of_tail_with_tight_spread():
    b = FakeBattery()
    b.soc_calc_capacity_remain = b.capacity * 0.99
    b.soc_top_cell_state = "upper"
    b.current_calc = 3.0                        # <= 0.02 C = 6 A
    for now in (0.0, 20.0, 40.0, 59.0):
        _packet(b, 3.50, now)
        assert b.soc_top_cell_state != "full"
    _packet(b, 3.50, 60.0)
    assert b.soc_top_cell_state == "full"
    assert b.soc_calc_capacity_remain == b.capacity
    assert b.history.timestamp_last_full_charge == 60


def test_a_packet_gap_restarts_the_tail_hold():
    b = FakeBattery()
    b.soc_calc_capacity_remain = b.capacity * 0.99
    b.soc_top_cell_state = "upper"
    _packet(b, 3.50, 0.0)
    _packet(b, 3.50, 20.0)
    _packet(b, 3.50, 60.0)                      # 40 s without a packet: hold restarts here
    assert b.soc_top_cell_state != "full"
    for now in (80.0, 100.0):
        _packet(b, 3.50, now)
    _packet(b, 3.50, 120.0)                     # 60 s continuous since 60
    assert b.soc_top_cell_state == "full"


def test_tail_hold_resets_when_the_condition_drops():
    b = FakeBattery()
    b.soc_calc_capacity_remain = b.capacity * 0.99
    b.soc_top_cell_state = "upper"
    _packet(b, 3.50, 0.0)
    _packet(b, 3.50, 30.0)
    b.current_calc = 50.0
    _packet(b, 3.50, 31.0)                      # too much current -> hold reset
    b.current_calc = 3.0
    _packet(b, 3.50, 40.0)                      # hold restarts at 40 s
    for now in (60.0, 80.0, 99.0):
        _packet(b, 3.50, now)
    assert b.soc_top_cell_state != "full"
    _packet(b, 3.50, 100.0)
    assert b.soc_top_cell_state == "full"


def test_wide_cell_spread_never_promotes_to_full():
    b = FakeBattery()
    b.soc_calc_capacity_remain = b.capacity * 0.99
    b.soc_top_cell_state = "upper"
    for now in (0.0, 30.0, 61.0, 120.0):
        _packet(b, 3.50, now, spread=0.020)
    assert b.soc_top_cell_state != "full"
    assert b.soc_calc_capacity_remain < b.capacity


def test_latch_rearms_only_after_a_genuine_discharge():
    b = FakeBattery()
    b.soc_top_cell_state = "full"
    b.current_calc = -5.0
    b.soc_calc_capacity_remain = b.capacity * 0.96
    _packet(b, 3.49, 0.0)                       # 96 % / 3.49 V: no re-arm
    assert b.soc_top_cell_state == "full"

    b.soc_calc_capacity_remain = b.capacity * 0.94
    _packet(b, 3.45, 5.0)                       # deep enough, but cell still high: no re-arm
    assert b.soc_top_cell_state == "full"

    b.soc_calc_capacity_remain = b.capacity * 0.95
    _packet(b, 3.39, 10.0)                      # <= 95 % AND < 3.40 V
    assert b.soc_top_cell_state == "armed"
