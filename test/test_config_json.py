import importlib.util
import json
import math
import sys
import types
from pathlib import Path

SB_DIR = Path(__file__).resolve().parents[1] / "dbus-serialbattery"
DBUSHELPER_PATH = SB_DIR / "dbushelper.py"


def _load_dbushelper_with_stubs(monkeypatch, **overrides):
    fake_utils = types.ModuleType("utils")
    fake_utils.POLL_INTERVAL = 5000.0
    fake_utils.MIN_CELL_VOLTAGE = 2.80
    fake_utils.MAX_CELL_VOLTAGE = 3.55
    fake_utils.FLOAT_CELL_VOLTAGE = 3.48
    fake_utils.MAX_BATTERY_CHARGE_CURRENT = 200.0
    fake_utils.MAX_BATTERY_DISCHARGE_CURRENT = 200.0
    fake_utils.CVL_CONTROLLER_MODE = 1
    fake_utils.SOC_CALCULATION = True
    fake_utils.SOC_TOP_CELL_CALIBRATION = True
    fake_utils.SOC_TOP_CELL_VOLTAGE = 3.50
    fake_utils.CCCM_CV_ENABLE = True
    fake_utils.DCCM_CV_ENABLE = True
    fake_utils.CELL_VOLTAGES_WHILE_CHARGING = [3.60, 3.55, 3.525, 3.50, 3.475, 3.45, 3.42]
    fake_utils.MAX_CHARGE_CURRENT_CV = [0.0, 2.0, 6.0, 12.0, 30.0, 70.0, 200.0]
    fake_utils.CELL_VOLTAGES_WHILE_DISCHARGING = [2.80, 2.85, 2.90, 3.00, 3.10]
    fake_utils.MAX_DISCHARGE_CURRENT_CV = [0.0, 1.0, 10.0, 50.0, 200.0]
    fake_utils.logger = types.SimpleNamespace(
        info=lambda *a, **k: None,
        debug=lambda *a, **k: None,
        warning=lambda *a, **k: None,
        error=lambda *a, **k: None,
    )
    fake_utils.publish_config_variables = lambda *a, **k: None
    fake_utils.get_venus_os_version = lambda: "3.90"
    fake_utils.get_venus_os_device_type = lambda: "Cerbo GX"
    for k, v in overrides.items():
        setattr(fake_utils, k, v)

    for name in ("dbus", "vedbus", "ve_utils", "settingsdevice"):
        if name not in sys.modules:
            m = types.ModuleType(name)
            if name == "vedbus":
                m.VeDbusService = object
            elif name == "ve_utils":
                m.get_vrm_portal_id = lambda: "deadbeef"
            elif name == "settingsdevice":
                m.SettingsDevice = object
            elif name == "dbus":
                bus_mod = types.SimpleNamespace(BusConnection=type("BusConnection", (), {"TYPE_SYSTEM": 1, "TYPE_SESSION": 2}))
                m.bus = bus_mod
                m.String = str
                m.Boolean = bool
                m.Int64 = int
                m.Double = float
            monkeypatch.setitem(sys.modules, name, m)
    monkeypatch.setitem(sys.modules, "utils", fake_utils)

    # Load into an isolated module name so sys.modules["dbushelper"] is never polluted.
    spec = importlib.util.spec_from_file_location("_test_dbushelper_cfg", DBUSHELPER_PATH)
    assert spec is not None and spec.loader is not None
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def test_build_config_json_compact_and_accurate(monkeypatch):
    dbushelper = _load_dbushelper_with_stubs(monkeypatch)
    raw = dbushelper.build_config_json()
    assert len(raw.encode("utf-8")) < 2048
    data = json.loads(raw)
    assert data["schema"] == "sb.config.v1"
    assert data["poll_interval_s"] == 5.0
    assert data["max_cell_voltage"] == 3.55
    assert data["float_cell_voltage"] == 3.48
    assert data["cvl_controller_mode"] == 1
    assert data["soc_top_cell_calibration"] is True
    assert data["cell_voltages_while_charging"] == [3.6, 3.55, 3.525, 3.5, 3.475, 3.45, 3.42]
    assert data["max_charge_current_cv_fraction"] == [0.0, 0.01, 0.03, 0.06, 0.15, 0.35, 1.0]
    assert data["max_discharge_current_cv_fraction"] == [0.0, 0.005, 0.05, 0.25, 1.0]


def test_build_config_json_edge_cases(monkeypatch):
    dbushelper = _load_dbushelper_with_stubs(
        monkeypatch,
        POLL_INTERVAL=None,
        MAX_BATTERY_CHARGE_CURRENT=0.0,
        MAX_CELL_VOLTAGE=math.nan,
        FLOAT_CELL_VOLTAGE=math.inf,
    )
    raw = dbushelper.build_config_json()
    assert "NaN" not in raw and "Infinity" not in raw
    data = json.loads(raw)
    assert data["poll_interval_s"] is None
    assert data["max_charge_current_cv_fraction"] == []
    assert data["max_cell_voltage"] is None
    assert data["float_cell_voltage"] is None
