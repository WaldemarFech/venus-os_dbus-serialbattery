"""Regression tests for Audit fixes in dbus-serialbattery."""
import ast
import math
import pathlib
import types

import pytest

HERE = pathlib.Path(__file__).resolve().parent
DRIVER = HERE.parent / "dbus-serialbattery"
BATTERY_SRC = (DRIVER / "battery.py").read_text(encoding="utf-8")
DBUSHELPER_SRC = (DRIVER / "dbushelper.py").read_text(encoding="utf-8")
UTILS_SRC = (DRIVER / "utils.py").read_text(encoding="utf-8")


def _load_soc_calc(utils, now_box):
    tree = ast.parse(BATTERY_SRC)
    fn = next(
        node
        for node in ast.walk(tree)
        if isinstance(node, ast.FunctionDef) and node.name == "soc_calculation"
    )
    module = ast.Module(body=[fn], type_ignores=[])
    ast.fix_missing_locations(module)
    ns = {
        "math": math,
        "time": lambda: now_box[0],
        "utils": utils,
        "logger": types.SimpleNamespace(info=lambda *a, **k: None, debug=lambda *a, **k: None),
    }
    exec(compile(module, str(DRIVER / "battery.py"), "exec"), ns)
    return ns["soc_calculation"]


class _FakeBatt:
    def __init__(self, remain=150.0, capacity=300.0, last_t=1000.0, current_calc=0.0):
        self.capacity = capacity
        self.soc_calc_capacity_remain = remain
        self.soc_calc_capacity_remain_last_time = last_t
        self.soc_calc_reset_start_time = None
        self.soc_calc = 50.0
        self.soc = 50.0
        self.current_calc = current_calc
        self.soc_top_cell_voltages = None

    def get_min_cell_voltage(self):
        return 3.30


def _utils(**over):
    base = dict(
        SOC_TOP_CELL_CALIBRATION=False,
        MIN_CELL_VOLTAGE=2.8,
        SOC_CALC_MAX_DT_S=0.0,
        SOC_CALC_CURRENT_DEADBAND_A=0.0,
        SOC_CALC_CHARGE_EFFICIENCY=1.0,
    )
    base.update(over)
    return types.SimpleNamespace(**base)


def test_soc_calculation_default_neutral_and_backward_clock_clamp():
    now_box = [4600.0]  # 3600 s gap with default 0.0 (= no upper cap)
    fn = _load_soc_calc(_utils(), now_box)
    b = _FakeBatt(remain=150.0, capacity=300.0, last_t=1000.0, current_calc=-1.0)
    fn(b)
    assert b.soc_calc_capacity_remain == pytest.approx(149.0)

    # Backward clock step clamps to 0.0 s.
    now_box[0] = 4590.0
    fn(b)
    assert b.soc_calc_capacity_remain == pytest.approx(149.0)


def test_soc_calculation_clamps_dt_and_guards_nonfinite_params():
    now_box = [4600.0]
    fn = _load_soc_calc(
        _utils(
            SOC_CALC_MAX_DT_S=60.0,
            SOC_CALC_CURRENT_DEADBAND_A=float("inf"),
            SOC_CALC_CHARGE_EFFICIENCY=float("nan"),
        ),
        now_box,
    )
    b = _FakeBatt(remain=150.0, capacity=300.0, last_t=1000.0, current_calc=60.0)
    fn(b)
    # max_dt=60s -> +1.0 Ah; non-finite deadband/eff safely ignored (never freezes to 0 or NaN!).
    assert b.soc_calc_capacity_remain == pytest.approx(151.0)


def test_soc_calculation_deadband_suppresses_bias_only():
    now_box = [1060.0]
    fn = _load_soc_calc(_utils(SOC_CALC_CURRENT_DEADBAND_A=0.20), now_box)
    b = _FakeBatt(remain=150.0, last_t=1000.0, current_calc=-0.15)
    fn(b)
    assert b.soc_calc_capacity_remain == pytest.approx(150.0)

    now_box[0] = 1120.0
    b.current_calc = -30.0
    fn(b)
    assert b.soc_calc_capacity_remain == pytest.approx(149.5)


def test_soc_calculation_charge_efficiency_applies_to_charge_only():
    now_box = [1060.0]
    fn = _load_soc_calc(_utils(SOC_CALC_CHARGE_EFFICIENCY=0.96), now_box)
    b = _FakeBatt(remain=150.0, last_t=1000.0, current_calc=60.0)
    fn(b)
    assert b.soc_calc_capacity_remain == pytest.approx(150.96)

    now_box[0] = 1120.0
    b.current_calc = -60.0
    fn(b)
    assert b.soc_calc_capacity_remain == pytest.approx(149.96)


def test_control_voltage_recovery_timer_resets_and_fstring_valid():
    ast.parse(BATTERY_SRC)
    ast.parse(DBUSHELPER_SRC)
    ast.parse(UTILS_SRC)

    # Locate the recovery reset block specifically inside manage_charge_voltage_limit.
    tree = ast.parse(BATTERY_SRC)
    fn = next(n for n in ast.walk(tree) if isinstance(n, ast.FunctionDef) and n.name == "manage_charge_voltage_limit")
    assigns_none = [
        node for node in ast.walk(fn)
        if isinstance(node, ast.Assign)
        and any(isinstance(t, ast.Attribute) and t.attr == "control_voltage_last_limit_time" for t in node.targets)
        and isinstance(node.value, ast.Constant) and node.value.value is None
    ]
    compares_as_stmt = [
        node for node in ast.walk(fn)
        if isinstance(node, ast.Expr)
        and isinstance(node.value, ast.Compare)
        and isinstance(node.value.left, ast.Attribute)
        and node.value.left.attr == "control_voltage_last_limit_time"
    ]
    assert len(assigns_none) == 1
    assert len(compares_as_stmt) == 0

    assert 'f"in {soc_reset_in_days} d"' in BATTERY_SRC
    assert 'else "in {soc_reset_in_days} d"' not in BATTERY_SRC


def test_dbushelper_state_save_throttle_runs_on_first_call_and_every_15s():
    # Execute the exact guard snippet from dbushelper.py at t=0, 1, 14, 15, 16, and pending=True.
    src_lines = DBUSHELPER_SRC.splitlines()
    idx = next(i for i, ln in enumerate(src_lines) if ln.strip().startswith("last_state_save = "))
    snippet = "\n".join(ln[8:] for ln in src_lines[idx : idx + 4])
    clock = [0.0]
    saves = []
    self_obj = types.SimpleNamespace(
        battery=types.SimpleNamespace(soc_top_cell_persist_pending=False),
        state_persisted_time=None,
        save_current_battery_state=lambda: saves.append(clock[0]),
    )
    ns = {"self": self_obj, "monotonic": lambda: clock[0]}
    for t in (0.0, 1.0, 14.0, 15.0, 16.0):
        clock[0] = t
        exec(snippet, ns)
    assert saves == [0.0, 15.0]

    # Pending top-cell event bypasses the 15 s wait immediately.
    clock[0] = 17.0
    self_obj.battery.soc_top_cell_persist_pending = True
    exec(snippet, ns)
    assert saves == [0.0, 15.0, 17.0]
