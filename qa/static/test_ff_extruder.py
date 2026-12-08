"""The Creator 5 shared-extruder-stepper adapter (ff_extruder.py).

kinematics.extruder is replaced by fakes that keep the shape of the fork's
own classes where the adapter touches them: PrinterExtruder builds an
ExtruderStepper only when step_pin/dir_pin/rotation_distance read non-None,
[extruder] makes itself the toolhead's extruder, and ExtruderStepper
registers SET_PRESSURE_ADVANCE as bound methods at construction.
"""

import importlib.util
import sys
import types

import pytest

from lib.paths import ROOT


MODULE = (ROOT / "pkgs" / "klipper" / "payload" / "klipper" /
          "klippy" / "extras" / "ff_extruder.py")
CONFIG = (ROOT / "pkgs" / "klipper-config" / "payload" / "config" /
          "ff-toolchange.cfg")

STEPPER_VALUES = {
    "step_pin": "eboard:PB14",
    "dir_pin": "eboard:PB15",
    "enable_pin": "!eboard:PB12",
    "microsteps": "16",
    "gear_ratio": "6.5:1",
    "rotation_distance": "19.15",
    "full_steps_per_rotation": "200",
    "nozzle_diameter": "0.4",
}
PA = {"extruder": 0.02, "extruder1": 0.03, "extruder2": 0.025,
      "extruder3": 0.052}


class ConfigError(Exception):
    pass


class CommandError(Exception):
    pass


class FakeConfig:
    error = ConfigError

    def __init__(self, printer, name, values):
        self.printer = printer
        self.name = name
        self.values = dict(values)
        self.accessed = set()

    def get_printer(self):
        return self.printer

    def get_name(self):
        return self.name

    def get(self, option, default=None):
        self.accessed.add(option)
        return self.values.get(option, default)

    def getfloat(self, option, default=None, **_kw):
        self.accessed.add(option)
        return float(self.values.get(option, default))


class FakeGCmd:
    def __init__(self, **params):
        self.params = params
        self.responses = []

    def get_float(self, name, default=None, **_kw):
        return float(self.params[name]) if name in self.params else default

    def respond_info(self, msg, log=True):
        self.responses.append(msg)

    def error(self, msg):
        return CommandError(msg)


class FakeGCode:
    def __init__(self):
        self.mux = {}

    def register_mux_command(self, cmd, key, value, func, desc=None):
        assert (cmd, value) not in self.mux, "mux registered twice"
        self.mux[(cmd, value)] = func

    def run(self, cmd, extruder=None, **params):
        gcmd = FakeGCmd(**params)
        self.mux[(cmd, extruder)](gcmd)
        return gcmd


class FakeStepper:
    def __init__(self):
        self.position = 0.
        self.trapq = None
        self.history = []

    def set_position(self, pos):
        self.position = pos[0]
        self.history.append(("pos", pos[0]))

    def set_trapq(self, trapq):
        prev, self.trapq = self.trapq, trapq
        return prev


class FakeToolhead:
    def __init__(self):
        self.extruder = None
        self.commanded_e = 0.
        self.flushes = 0

    def set_extruder(self, extruder, extrude_pos):
        self.extruder = extruder
        self.commanded_e = extrude_pos

    def get_extruder(self):
        return self.extruder

    def get_position(self):
        return [0., 0., 0., self.commanded_e]

    def flush_step_generation(self):
        self.flushes += 1


class FakeHeater:
    can_extrude = True

    def get_status(self, eventtime):
        return {"temperature": 220., "target": 220.}


class FakeExtruderStepper:
    def __init__(self, config):
        self.printer = config.get_printer()
        self.name = config.get_name().split()[-1]
        self.pressure_advance = self.pressure_advance_smooth_time = 0.
        self.config_pa = config.getfloat("pressure_advance", 0.)
        self.config_smooth_time = config.getfloat(
            "pressure_advance_smooth_time", 0.040)
        self.stepper = FakeStepper()
        self.motion_queue = None
        self.applied = []
        gcode = self.printer.lookup_object("gcode")
        if self.name == "extruder":
            gcode.register_mux_command(
                "SET_PRESSURE_ADVANCE", "EXTRUDER", None,
                self.cmd_default_SET_PRESSURE_ADVANCE)
        gcode.register_mux_command("SET_PRESSURE_ADVANCE", "EXTRUDER",
                                   self.name, self.cmd_SET_PRESSURE_ADVANCE)
        enable = self.printer.lookup_object("stepper_enable")
        enable.enable_lines[self.name] = ("enable-line", self.name)

    def _set_pressure_advance(self, pa, smooth):
        self.applied.append((pa, smooth))
        self.pressure_advance = pa
        self.pressure_advance_smooth_time = smooth

    def find_past_position(self, print_time):
        return self.stepper.position + print_time

    def get_status(self, eventtime):
        return {"pressure_advance": self.pressure_advance,
                "smooth_time": self.pressure_advance_smooth_time,
                "motion_queue": self.motion_queue}

    def cmd_default_SET_PRESSURE_ADVANCE(self, gcmd):
        raise AssertionError("Klipper's default handler ran")

    def cmd_SET_PRESSURE_ADVANCE(self, gcmd):
        self._set_pressure_advance(
            gcmd.get_float("ADVANCE", self.pressure_advance),
            gcmd.get_float("SMOOTH_TIME", self.pressure_advance_smooth_time))


class FakePrinterExtruder:
    def __init__(self, config, extruder_num):
        self.printer = config.get_printer()
        self.name = config.get_name()
        self.last_position = 0.
        self.heater = FakeHeater()
        self.trapq = object()
        self.extruder_stepper = None
        if (config.get("step_pin", None) is not None
                or config.get("dir_pin", None) is not None
                or config.get("rotation_distance", None) is not None):
            self.extruder_stepper = FakeExtruderStepper(config)
            self.extruder_stepper.stepper.set_trapq(self.trapq)
        if self.name == "extruder":
            self.printer.lookup_object("toolhead").set_extruder(self, 0.)

    def get_status(self, eventtime):
        sts = self.heater.get_status(eventtime)
        sts["can_extrude"] = self.heater.can_extrude
        if self.extruder_stepper is not None:
            sts.update(self.extruder_stepper.get_status(eventtime))
        return sts

    def get_name(self):
        return self.name

    def get_trapq(self):
        return self.trapq

    def find_past_position(self, print_time):
        if self.extruder_stepper is None:
            return 0.
        return self.extruder_stepper.find_past_position(print_time)


class FakePrinter:
    config_error = ConfigError
    command_error = CommandError

    def __init__(self):
        self.gcode = FakeGCode()
        self.objects = {
            "gcode": self.gcode,
            "stepper_enable": types.SimpleNamespace(enable_lines={}),
        }
        self.handlers = {}
        self.rollover = {}

    def lookup_object(self, name, default=None):
        return self.objects.get(name, default)

    def register_event_handler(self, event, callback):
        self.handlers.setdefault(event, []).append(callback)

    def send_event(self, event):
        for cb in self.handlers.get(event, []):
            cb()

    def set_rollover_info(self, name, info):
        self.rollover[name] = info


@pytest.fixture
def klipper(monkeypatch):
    fake_extruder = types.ModuleType("kinematics.extruder")
    fake_extruder.PrinterExtruder = FakePrinterExtruder
    fake_extruder.ExtruderStepper = FakeExtruderStepper
    fake_kinematics = types.ModuleType("kinematics")
    fake_kinematics.extruder = fake_extruder
    monkeypatch.setitem(sys.modules, "kinematics", fake_kinematics)
    monkeypatch.setitem(sys.modules, "kinematics.extruder", fake_extruder)
    saved = {(cls, k): v for cls in (FakePrinterExtruder, FakeExtruderStepper)
             for k, v in vars(cls).items() if callable(v)}
    spec = importlib.util.spec_from_file_location("test_ff_extruder_mod",
                                                  MODULE)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    yield module
    for (cls, k), v in saved.items():
        setattr(cls, k, v)


def boot(module, with_adapter=True):
    """What klippy._read_config does: extras, then the toolhead's extruders."""
    printer = FakePrinter()
    adapter = None
    if with_adapter:
        adapter = module.load_config(FakeConfig(printer, "ff_extruder", {}))
    toolhead = FakeToolhead()
    printer.objects["toolhead"] = toolhead
    configs = {}
    for i in range(4):
        name = "extruder%s" % (i or "")
        values = dict(STEPPER_VALUES, pressure_advance=PA[name],
                      pressure_advance_smooth_time=0.02)
        configs[name] = FakeConfig(printer, name, values)
        printer.objects[name] = FakePrinterExtruder(configs[name], i)
    printer.send_event("klippy:connect")
    return printer, adapter, configs


def activate(printer, name, extrude_pos=None):
    """ACTIVATE_EXTRUDER (extrude_pos=last_position) or AFC's set_extruder."""
    toolhead = printer.lookup_object("toolhead")
    extruder = printer.lookup_object(name)
    toolhead.flush_step_generation()
    toolhead.set_extruder(extruder, extruder.last_position
                          if extrude_pos is None else extrude_pos)
    printer.send_event("extruder:activate_extruder")


def test_config_enables_the_adapter():
    sections = [line.strip() for line in CONFIG.read_text().splitlines()]
    assert "[ff_extruder]" in sections


def test_one_physical_stepper_for_four_extruders(klipper):
    printer, adapter, configs = boot(klipper)
    shared = printer.lookup_object("extruder")
    assert isinstance(shared.extruder_stepper, FakeExtruderStepper)
    for name in ("extruder1", "extruder2", "extruder3"):
        logical = printer.lookup_object(name)
        # The motor IS shared; AFC's direct moves reach it through here.
        assert logical.extruder_stepper is shared.extruder_stepper
        # FlashForge's repeated options are consumed, not left unused.
        assert set(STEPPER_VALUES) - {"nozzle_diameter"} <= \
            configs[name].accessed
        assert {"pressure_advance", "pressure_advance_smooth_time"} <= \
            configs[name].accessed
    lines = printer.lookup_object("stepper_enable").enable_lines
    assert set(lines) == {"extruder", "extruder1", "extruder2", "extruder3"}
    assert all(line is lines["extruder"] for line in lines.values())
    assert shared.extruder_stepper.motion_queue == "extruder"


def test_without_the_section_klipper_builds_four_steppers(klipper):
    printer, _adapter, _configs = boot(klipper, with_adapter=False)
    steppers = {id(printer.lookup_object("extruder%s" % (i or ""))
                   .extruder_stepper) for i in range(4)}
    assert len(steppers) == 4


def test_activation_moves_the_motor_to_the_new_queue(klipper):
    printer, _adapter, _configs = boot(klipper)
    motor = printer.lookup_object("extruder").extruder_stepper
    t2 = printer.lookup_object("extruder2")
    t2.last_position = 123.4
    activate(printer, "extruder2")
    assert motor.motion_queue == "extruder2"
    assert motor.stepper.trapq is t2.get_trapq()
    assert motor.stepper.position == 123.4
    assert motor.applied[-1] == (PA["extruder2"], 0.02)


def test_afc_activation_follows_the_toolhead_e_not_last_position(klipper):
    """AFC_lane.activate_toolhead_extruder calls set_extruder(ext, 0.)."""
    printer, _adapter, _configs = boot(klipper)
    motor = printer.lookup_object("extruder").extruder_stepper
    printer.lookup_object("extruder1").last_position = 5000.
    activate(printer, "extruder1", extrude_pos=0.)
    assert motor.stepper.position == 0.


def test_reactivating_the_same_extruder_leaves_the_motor_alone(klipper):
    printer, _adapter, _configs = boot(klipper)
    motor = printer.lookup_object("extruder").extruder_stepper
    activate(printer, "extruder3")
    before = list(motor.stepper.history)
    printer.send_event("extruder:activate_extruder")
    assert motor.stepper.history == before


def test_pressure_advance_is_kept_per_extruder(klipper):
    printer, _adapter, _configs = boot(klipper)
    gcode = printer.gcode
    motor = printer.lookup_object("extruder").extruder_stepper

    # T0 drives the motor; setting T2's PA must not touch it.
    applied = len(motor.applied)
    gcmd = gcode.run("SET_PRESSURE_ADVANCE", "extruder2", ADVANCE=0.041)
    assert len(motor.applied) == applied
    assert "pressure_advance: 0.041000" in gcmd.responses[0]
    assert printer.lookup_object("extruder2").get_status(0.)[
        "pressure_advance"] == 0.041

    activate(printer, "extruder2")
    assert motor.applied[-1] == (0.041, 0.02)

    # EXTRUDER=extruder names T0, not the motor T2 now drives.
    gcode.run("SET_PRESSURE_ADVANCE", "extruder", ADVANCE=0.09)
    assert motor.applied[-1] == (0.041, 0.02)
    assert printer.lookup_object("extruder").get_status(0.)[
        "pressure_advance"] == 0.09

    # The bare form is the active extruder's.
    gcode.run("SET_PRESSURE_ADVANCE", None, ADVANCE=0.05, SMOOTH_TIME=0.03)
    assert motor.applied[-1] == (0.05, 0.03)
    assert printer.lookup_object("extruder2").get_status(0.)[
        "smooth_time"] == 0.03

    activate(printer, "extruder")
    assert motor.applied[-1] == (0.09, 0.02)


def test_status_reports_each_extruders_own_values(klipper):
    printer, _adapter, _configs = boot(klipper)
    activate(printer, "extruder1")
    for name, pa in PA.items():
        sts = printer.lookup_object(name).get_status(0.)
        assert sts["pressure_advance"] == pa
        assert sts["temperature"] == 220.
    assert printer.lookup_object("extruder").get_status(0.)[
        "motion_queue"] == "extruder1"


def test_past_position_comes_from_the_motor_only_while_it_follows(klipper):
    printer, _adapter, _configs = boot(klipper)
    t1 = printer.lookup_object("extruder1")
    t1.last_position = 77.
    activate(printer, "extruder2")
    printer.lookup_object("extruder2").extruder_stepper.stepper.position = 10.
    assert printer.lookup_object("extruder2").find_past_position(1.) == 11.
    assert t1.find_past_position(1.) == 77.


def test_restart_rebinds_and_a_removed_section_restores_klipper(klipper):
    boot(klipper)
    # RESTART: same imported module, new Printer.
    printer, _adapter, _configs = boot(klipper)
    activate(printer, "extruder2")
    assert printer.lookup_object("extruder").extruder_stepper \
        .motion_queue == "extruder2"
    # RESTART after deleting [ff_extruder]: the class patches stay but are
    # bound to a Printer that no longer exists, so Klipper's own code runs.
    printer, _adapter, _configs = boot(klipper, with_adapter=False)
    assert printer.lookup_object("extruder2").extruder_stepper is not \
        printer.lookup_object("extruder").extruder_stepper


def test_refuses_a_late_or_second_section(klipper):
    printer = FakePrinter()
    klipper.load_config(FakeConfig(printer, "ff_extruder", {}))
    with pytest.raises(ConfigError):
        klipper.load_config(FakeConfig(printer, "ff_extruder", {}))
    late = FakePrinter()
    late.objects["toolhead"] = FakeToolhead()
    with pytest.raises(ConfigError):
        klipper.load_config(FakeConfig(late, "ff_extruder", {}))


class DirToggleMcu:
    """The eboard's stepper.c: each oid TOGGLES the shared dir pin when its
    own direction changes, and remembers only its own last direction."""

    def __init__(self):
        self.pin = 0
        self.last = {}

    def step(self, oid, direction):
        if self.last.get(oid, 0) != direction:
            self.last[oid] = direction
            self.pin ^= 1
        return 1 if self.pin == direction else -1   # +1: moved as asked


def test_the_failure_this_prevents():
    """Two PURGEs on T0 (ending in a retract), then T2 prints: with an oid
    per extruder the motor runs backwards; with one oid it cannot."""
    def run(oid_for):
        mcu = DirToggleMcu()
        mcu.step(oid_for("extruder"), 0)    # purge
        mcu.step(oid_for("extruder"), 1)    # purge retract
        return mcu.step(oid_for("extruder2"), 0)   # T2 prints
    assert run(lambda name: name) == -1
    assert run(lambda name: "extruder") == 1
