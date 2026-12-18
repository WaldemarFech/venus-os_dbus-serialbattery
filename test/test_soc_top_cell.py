"""Offline regression tests for opt-in JK top-cell SoC anchors.

Only the unavailable serial transport and D-Bus boundary are replaced. Battery,
configuration, history and persistence decision/write methods are production code.
"""

import ast
import importlib
import json
import struct
from pathlib import Path
import sys
from types import ModuleType
import traceback

import pytest


DRIVER = Path(__file__).resolve().parents[1] / "dbus-serialbattery"
sys.path.insert(0, str(DRIVER))
serial_stub = ModuleType("serial")
serial_stub.Serial = type("UnavailableSerialTransport", (), {})
sys.modules.setdefault("serial", serial_stub)
utils = importlib.import_module("utils")
battery_module = importlib.import_module("battery")
Battery, Cell = battery_module.Battery, battery_module.Cell


class Pack(Battery):
    def test_connection(self):
        return True

    def get_settings(self):
        return True

    def refresh_data(self):
        return True


@pytest.fixture(autouse=True)
def config(monkeypatch):
    monkeypatch.setattr(utils, "SOC_CALCULATION", True)
    monkeypatch.setattr(utils, "SOC_TOP_CELL_CALIBRATION", True, raising=False)
    monkeypatch.setattr(utils, "SOC_TOP_CELL_VOLTAGE", 3.5, raising=False)
    monkeypatch.setattr(utils, "SWITCH_TO_FLOAT_CELL_VOLTAGE_DIFF", 0.010)
    monkeypatch.setattr(utils, "SOC_CALC_PERSIST_INTERVAL", 3600)
    monkeypatch.setattr(utils, "HISTORY_PERSIST_INTERVAL", 3600)
    monkeypatch.setattr(battery_module, "time", lambda: 1000.0)


def pack(soc=60):
    result = Pack("synthetic", 9600, None)
    result.capacity = 100
    result.soc = soc
    result.current_calc = 0
    result.cell_count = 16
    result.cells = [Cell() for _ in range(16)]
    return result


def sample(result, voltages, current=0):
    result.current_calc = current
    for cell, voltage in zip(result.cells, voltages):
        cell.voltage = voltage
    result.soc_top_cell_voltages = tuple(voltages)
    result.soc_calc = result.soc_calculation()
    return result.soc_calc


def test_first_cell_at_target_anchors_99_and_keeps_raw_soc():
    result = pack()
    assert sample(result, [3.5] + [3.4] * 15) == 99
    assert result.soc == 60
    assert result.history.timestamp_last_full_charge is None


@pytest.mark.parametrize(
    "voltages,want",
    [
        ([3.5] * 16, 100),
        ([3.5] + [3.491] * 15, 100),
        ([3.5] + [3.49] * 15, 99),
        ([3.6] + [3.5] * 15, 99),
        ([3.3] * 16, 60),
    ],
)
def test_full_requires_top_target_and_strict_cell_spread(monkeypatch, voltages, want):
    result = pack()
    # 100 % needs the tail sustained for 60 s, so sample every 30 s.
    for offset in (0, 30, 60):
        monkeypatch.setattr(battery_module, "time", lambda offset=offset: 1000.0 + offset)
        sample(result, voltages)
    assert result.soc_calc == want
    assert (result.history.timestamp_last_full_charge is not None) == (want == 100)


@pytest.mark.parametrize(
    "voltages",
    [
        [3.5] * 15,
        [3.5] * 17,
        [3.5] * 15 + [None],
        [3.5] * 15 + [float("nan")],
        [3.5] * 15 + [float("inf")],
        [3.5] * 15 + [0],
    ],
)
def test_invalid_or_incomplete_cohort_cannot_calibrate(voltages):
    result = pack()
    assert sample(result, voltages) == 60


def test_retained_cells_without_fresh_cohort_cannot_calibrate():
    result = pack()
    for cell in result.cells:
        cell.voltage = 3.5
    result.soc_calc = result.soc_calculation()
    assert result.soc_calc == 60


def test_missing_soc_is_not_synthesized_even_with_top_cells():
    assert sample(pack(None), [3.5] * 16) is None


def test_coulomb_count_cannot_grant_full_without_cell_confirmation():
    result = pack(100)
    assert sample(result, [3.3] * 16) == 99


@pytest.mark.parametrize("first,want", [([3.5] + [3.4] * 15, 98), ([3.5] * 16, 98)])
def test_discharge_is_integrated_without_repeated_anchor(monkeypatch, first, want):
    result = pack()
    sample(result, first)
    monkeypatch.setattr(battery_module, "time", lambda: 4600.0)
    assert sample(result, first, -1) == want
    # Charging after a brief interruption must retain the same-cycle latch.
    assert sample(result, first, 0) == want


def test_discharge_below_top_rearms_next_charge_cycle(monkeypatch):
    result = pack()
    sample(result, [3.5] * 16)
    monkeypatch.setattr(battery_module, "time", lambda: 4600.0)
    # Anchored at 99 % (not an instant 100 %): 10 Ah discharge leaves 89 %,
    # which is below 95 % with the top cell under 3.40 V and rearms the latch.
    assert sample(result, [3.3] * 16, -10) == 89
    assert sample(result, [3.5] + [3.4] * 15, 1) == 99


def test_99_to_balanced_100_updates_full_history_once(monkeypatch):
    result = pack()
    assert sample(result, [3.5] + [3.4] * 15) == 99
    for now in (1000.0, 1030.0, 1060.0):
        monkeypatch.setattr(battery_module, "time", lambda now=now: now)
        assert sample(result, [3.5] * 16) == (100 if now == 1060.0 else 99)
    assert result.history.timestamp_last_full_charge == 1060
    monkeypatch.setattr(battery_module, "time", lambda: 1070.0)
    assert sample(result, [3.5] * 16) == 100
    assert result.history.timestamp_last_full_charge == 1060


def test_restart_keeps_99_latch_and_continues_coulomb_count():
    result = pack()
    result.soc_calc = 98.5
    result.soc_top_cell_state = "upper"
    assert sample(result, [3.5] + [3.4] * 15) == 98.5


def test_restart_keeps_confirmed_full_latch_without_reanchor():
    result = pack()
    result.soc_calc = 99.5
    result.soc_top_cell_state = "full"
    assert sample(result, [3.5] * 16) == 99.5
    assert result.history.timestamp_last_full_charge is None


def test_default_disabled_retains_original_soc_behavior(monkeypatch):
    monkeypatch.setattr(utils, "SOC_TOP_CELL_CALIBRATION", False)
    assert sample(pack(100), [3.3] * 16) == 100
    assert sample(pack(60), [3.5] * 16) == 60


def helper_for(result):
    """Load unmodified production persistence methods without Linux D-Bus imports."""
    tree = ast.parse((DRIVER / "dbushelper.py").read_text(encoding="utf-8"))
    source_class = next(node for node in tree.body if isinstance(node, ast.ClassDef) and node.name == "DbusHelper")
    names = {"soc_calc_persist_due", "history_persist_due", "save_current_battery_state", "publish_dbus", "publish_battery"}
    methods = [node for node in source_class.body if isinstance(node, ast.FunctionDef) and node.name in names]
    namespace = {
        "utils": utils,
        "monotonic": lambda: 1000.0,
        "time": lambda: 1005.0,
        "get_bus": lambda: None,
        "logger": utils.logger,
        "json": json,
        "sys": sys,
        "traceback": traceback,
    }
    exec(compile(ast.Module(body=methods, type_ignores=[]), "dbushelper.py", "exec"), namespace)
    helper_class = type("OfflinePersistence", (), {name: namespace[name] for name in names})
    helper = helper_class()
    helper.battery = result
    helper.path_battery = "/Settings/Devices/synthetic"
    helper.save_charge_details_last = {
        "allow_max_voltage": result.allow_max_voltage,
        "max_voltage_start_time": result.max_voltage_start_time,
        "soc_calc": 99,
        "soc_top_cell_state": "upper",
        "soc_reset_last_reached": result.soc_reset_last_reached,
        "history_values": "{}",
    }
    helper.soc_calc_persisted_time = 999
    helper.history_persisted_time = 999
    helper.history_calculated_last_time = 1005
    helper._dbusservice = {}
    helper.error = {"count": 0, "timestamp_first": None, "timestamp_last": None}
    helper.cell_voltages_good = None
    helper.telemetry_upload = lambda: None
    helper.writes = []

    def settings_write(bus, service, path, name, value):
        helper.writes.append((name, value))
        return True

    helper.set_settings = settings_write
    return helper


def test_99_to_100_persists_soc_latch_and_history_promptly_once(monkeypatch):
    result = pack()
    sample(result, [3.5] + [3.4] * 15)
    helper = helper_for(result)
    for now in (1000.0, 1030.0, 1060.0):
        monkeypatch.setattr(battery_module, "time", lambda now=now: now)
        assert sample(result, [3.5] * 16) == (100 if now == 1060.0 else 99)
    assert helper.save_current_battery_state()
    assert ("SocCalc", 100) in helper.writes
    receipts = [json.loads(value) for name, value in helper.writes if name == "SocTopCellState"]
    assert receipts == [{"version": 1, "state": "full", "soc": 100}]
    assert any(name == "HistoryValues" for name, value in helper.writes)
    before = list(helper.writes)
    assert helper.save_current_battery_state()
    assert helper.writes == before


def test_small_coulomb_changes_still_obey_hourly_flash_interval():
    result = pack()
    result.soc_calc = 98.999
    helper = helper_for(result)
    helper.save_current_battery_state()
    assert helper.writes == []


def test_manual_reset_callback_keeps_existing_unsupported_semantics():
    result = pack()
    result.soc_calc = 65
    assert result.reset_soc_callback("/Settings/ResetSoc", 75) is False
    assert result.soc_calc == 65


def test_tiny_discharge_from_full_keeps_coulomb_resolution(monkeypatch):
    result = pack()
    for now in (1000.0, 1030.0, 1060.0):
        monkeypatch.setattr(battery_module, "time", lambda now=now: now)
        sample(result, [3.5] * 16)
    # One hour after the sustained 100 % confirmation.
    monkeypatch.setattr(battery_module, "time", lambda: 4660.0)
    assert sample(result, [3.3] * 16, -0.1) == 99.9


def test_failed_history_write_is_retried_before_full_latch_is_saved(monkeypatch):
    result = pack()
    sample(result, [3.5] + [3.4] * 15)
    helper = helper_for(result)
    for now in (1000.0, 1030.0, 1060.0):
        monkeypatch.setattr(battery_module, "time", lambda now=now: now)
        sample(result, [3.5] * 16)
    real_write = helper.set_settings
    attempts = []

    def fail_first_history(bus, service, path, name, value):
        attempts.append(name)
        if name == "HistoryValues" and attempts.count(name) == 1:
            return False
        return real_write(bus, service, path, name, value)

    helper.set_settings = fail_first_history
    assert not helper.save_current_battery_state()
    assert result.soc_top_cell_persist_pending
    assert not any(name == "SocTopCellState" for name, value in helper.writes)
    assert helper.save_current_battery_state()
    assert attempts.count("HistoryValues") == 2
    assert any(name == "SocTopCellState" for name, value in helper.writes)


@pytest.mark.parametrize("enabled,expected", [(True, 99), (False, 100)])
def test_float_transition_cannot_bypass_cell_confirmation(monkeypatch, enabled, expected):
    monkeypatch.setattr(utils, "SOC_TOP_CELL_CALIBRATION", enabled)
    monkeypatch.setattr(utils, "GUI_PARAMETERS_SHOW_ADDITIONAL_INFO", False)
    result = pack()
    sample(result, [3.5] + [3.49] * 15)
    result.soc_calc = 99
    result.soc_calc_capacity_remain = 99
    result.max_battery_voltage = 56.8
    result.min_battery_voltage = 46.4
    result.allow_max_voltage = False
    result.control_voltage = 56.8
    result.charge_mode = "Absorption"
    hardware_calls = []
    result.trigger_soc_reset = lambda: hardware_calls.append(True)
    result.manage_charge_voltage_limit()
    assert result.charge_mode.startswith("Float")
    assert result.soc_calc_capacity_remain == expected
    assert bool(hardware_calls) == (not enabled)
    assert (result.history.timestamp_last_full_charge is not None) == (not enabled)


def jk_frame(voltages):
    data = bytearray(300)
    count = len(voltages) * 3
    data[1:3] = bytes([0x79, count])
    for index, value in enumerate(voltages):
        data[3 + index * 3 : 6 + index * 3] = struct.pack(">BH", index + 1, value)
    fields = [
        (3, 0x80, ">H", 20),
        (6, 0x81, ">H", 20),
        (9, 0x82, ">H", 20),
        (12, 0x83, ">H", 5600),
        (15, 0x84, ">H", 32768),
        (18, 0x85, ">B", 60),
        (22, 0x87, ">H", 1),
        (30, 0x8A, ">H", 16),
        (33, 0x8B, ">H", 0),
        (36, 0x8C, ">H", 3),
        (66, 0x97, ">H", 100),
        (72, 0x99, ">H", 100),
        (84, 0x9D, ">B", 0),
        (121, 0xAA, ">L", 100),
        (155, 0xB4, ">8s", b"Test"),
        (164, 0xB5, ">4s", b"2411"),
        (174, 0xB7, ">15s", b"synthetic"),
        (197, 0xBA, ">24s", b"test"),
    ]
    for offset, tag, format_string, value in fields:
        encoded = struct.pack(format_string, value)
        data[count + offset] = tag
        data[count + offset + 1 : count + offset + 1 + len(encoded)] = encoded
    return bytes(data)


@pytest.mark.parametrize("last_voltage,want", [(3500, 99), (0, 60)])
def test_real_jk_parser_rejects_invalid_fresh_value_despite_retained_cell(monkeypatch, last_voltage, want):
    driver = importlib.import_module("bms.jkbms").Jkbms("synthetic", 9600, None)
    driver.cell_count = 16
    driver.cells = [Cell() for _ in range(16)]
    for cell in driver.cells:
        cell.voltage = 3.5
    monkeypatch.setattr(driver, "read_serial_data_jkbms", lambda command: jk_frame([3500] * 15 + [last_voltage]))
    assert driver.refresh_data()
    driver.current_calc = 0
    assert driver.soc_calculation() == want
    assert driver.cells[-1].voltage == 3.5


@pytest.mark.parametrize("last_voltage,want", [(3500, 99), (0, 60)])
def test_real_jk_pb_parser_rejects_invalid_fresh_value_despite_retained_cell(monkeypatch, last_voltage, want):
    driver = importlib.import_module("bms.jkbms_pb").Jkbms_pb("synthetic", 9600, None)
    driver.cell_count = 16
    driver.capacity = 100
    driver.cells = [Cell() for _ in range(16)]
    data = bytearray(299)
    for index, value in enumerate([3500] * 15 + [last_voltage]):
        struct.pack_into("<H", data, 6 + index * 2, value)
        driver.cells[index].voltage = 3.5
    data[173] = 60
    monkeypatch.setattr(driver, "read_serial_data_jkbms_pb", lambda command, length: bytes(data))
    assert driver.refresh_data()
    driver.current_calc = 0
    assert driver.soc_calculation() == want
    assert driver.cells[-1].voltage == 3.5


@pytest.mark.parametrize("charge", [0.1, 0.096])
def test_natural_or_rounded_full_reentry_needs_fresh_cell_proof(monkeypatch, charge):
    result = pack()
    for now in (1000.0, 1030.0, 1060.0):
        monkeypatch.setattr(battery_module, "time", lambda now=now: now)
        assert sample(result, [3.5] * 16) == (100 if now == 1060.0 else 99)
    monkeypatch.setattr(battery_module, "time", lambda: 4660.0)
    assert sample(result, [3.3] * 16, -0.1) == 99.9
    monkeypatch.setattr(battery_module, "time", lambda: 8260.0)
    assert sample(result, [3.3] * 16, charge) == 99
    for now in (8260.0, 8290.0, 8320.0):
        monkeypatch.setattr(battery_module, "time", lambda now=now: now)
        assert sample(result, [3.5] * 16, 0) == (100 if now == 8320.0 else 99)


def test_partial_rearm_write_restarts_conservatively_and_allows_next_anchor():
    result = pack()
    result.soc_calc = 90
    result.restore_soc_top_cell_state(json.dumps({"version": 1, "state": "full", "soc": 100}))
    assert result.soc_calc == 90
    assert sample(result, [3.5] + [3.4] * 15) == 99


def test_coherent_receipt_restores_full_latch_without_new_anchor():
    result = pack()
    result.soc_calc = 99.9
    result.restore_soc_top_cell_state(json.dumps({"version": 1, "state": "full", "soc": 99.9}))
    assert sample(result, [3.5] * 16) == 99.9


@pytest.mark.parametrize("value", ["full", "{}", '{"version":1,"state":"full","soc":NaN}', '{"version":1,"state":"full","soc":101}'])
def test_bad_receipt_never_restores_full_authority(value):
    result = pack()
    result.soc_calc = 100
    result.restore_soc_top_cell_state(value)
    assert sample(result, [3.3] * 16) == 99


def test_nonfinite_saved_soc_does_not_restore_full_authority():
    result = pack(None)
    result.soc_calc = float("nan")
    result.restore_soc_top_cell_state(json.dumps({"version": 1, "state": "full", "soc": 100}))
    assert sample(result, [3.3] * 16) is None


def test_restart_at_saved_100_needs_current_full_cell_proof():
    result = pack()
    result.soc_calc = 100
    result.restore_soc_top_cell_state(json.dumps({"version": 1, "state": "full", "soc": 100}))
    assert sample(result, [3.3] * 16) == 99


def test_small_discharge_after_99_does_not_repeat_anchor_or_flash_writes(monkeypatch):
    result = pack()
    sample(result, [3.5] + [3.4] * 15)
    helper = helper_for(result)
    helper.save_current_battery_state()
    initial_writes = list(helper.writes)
    monkeypatch.setattr(battery_module, "time", lambda: 4600.0)
    assert sample(result, [3.3] * 16, -0.1) == 98.9
    assert sample(result, [3.5] + [3.4] * 15, 0) == 98.9
    helper.save_current_battery_state()
    assert helper.writes == initial_writes


def test_one_point_discharge_after_99_keeps_latch(monkeypatch):
    result = pack()
    sample(result, [3.5] + [3.4] * 15)
    monkeypatch.setattr(battery_module, "time", lambda: 4600.0)
    assert sample(result, [3.3] * 16, -1) == 98
    # A 1 % dip is not a genuine discharge (needs <= 95 % AND < 3.40 V).
    assert sample(result, [3.5] + [3.4] * 15, 0) == 98


def test_hourly_checkpoint_retries_after_scalar_saved_but_history_failed():
    result = pack()
    result.soc_calc = 98.9
    result.soc_top_cell_state = "upper"
    helper = helper_for(result)
    helper.soc_calc_persisted_time = -3000
    helper.history_persisted_time = -3000
    result.history.charged_energy = 1
    real_write = helper.set_settings
    failed = []

    def fail_history_once(bus, service, path, name, value):
        if name == "HistoryValues" and not failed:
            failed.append(True)
            return False
        return real_write(bus, service, path, name, value)

    helper.set_settings = fail_history_once
    assert not helper.save_current_battery_state()
    assert result.soc_top_cell_persist_pending
    assert helper.save_current_battery_state()
    receipts = [json.loads(value) for name, value in helper.writes if name == "SocTopCellState"]
    assert receipts == [{"version": 1, "state": "upper", "soc": 98.9}]


def test_real_publication_keeps_raw_soc_and_saves_anchor_on_15_second_boundary(monkeypatch):
    monkeypatch.setattr(utils, "TIME_TO_GO_ENABLE", False)
    monkeypatch.setattr(utils, "TIME_TO_SOC_POINTS", [])
    result = pack()
    sample(result, [3.5] + [3.4] * 15)
    helper = helper_for(result)
    for now in (1000.0, 1030.0, 1060.0):
        monkeypatch.setattr(battery_module, "time", lambda now=now: now)
        sample(result, [3.5] * 16)
    helper.publish_dbus()
    assert helper._dbusservice["/Soc"] == 100
    assert helper._dbusservice["/SocBms"] == 60
    assert ("SocCalc", 100) in helper.writes


def test_real_poll_boundary_cannot_reuse_previous_packet(monkeypatch):
    monkeypatch.setattr(utils, "TIME_TO_GO_ENABLE", False)
    monkeypatch.setattr(utils, "TIME_TO_SOC_POINTS", [])
    result = pack()
    result.soc_top_cell_voltages = tuple([3.5] * 16)
    result.current = 0
    result.voltage = 56
    for cell in result.cells:
        cell.voltage = 3.5
    result.manage_charge_voltage = lambda: None
    result.manage_charge_and_discharge_current = lambda: None
    helper = helper_for(result)

    class Loop:
        def quit(self):
            pytest.fail("Production poll unexpectedly requested driver restart")

    helper.publish_battery(Loop())
    assert helper._dbusservice["/Soc"] == 60
    assert helper._dbusservice["/SocBms"] == 60
