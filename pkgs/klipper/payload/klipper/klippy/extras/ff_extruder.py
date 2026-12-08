# Creator 5 shared-extruder-stepper adapter
#
# Copyright (C) 2026
#
# This file may be distributed under the terms of the GNU GPLv3 license.
"""One physical extruder motor behind four logical extruders.

The Creator 5 carriage has ONE extruder driver (eboard PB14/PB15/PB12) that
drives whichever head is mounted. FlashForge's printer.cfg nevertheless
repeats that motor's pins in all four [extruderN] sections, and
[duplicate_pin_override] lets unmodified Klipper build four MCU steppers on
the same step and dir pins.

That is not harmless. The MCU never writes a stepper's direction pin; it
TOGGLES it whenever that stepper's own direction changes, and each of the
four steppers only remembers its own last direction. Once one of them last
moved backwards (a purge or load ends in a retract), the pin is flipped
under the other three, and the next head to print runs its motor in reverse:
extrusion retracts and retraction extrudes, until something toggles the pin
back. On hardware: two PURGEs on T0, then a print on T2 that walked its
filament out of the hotend and paused on a clog.

So exactly one MCU stepper exists. Klipper loads configured extras before
toolhead.add_printer_objects() creates the extruders, and in that window this
module adapts kinematics.extruder:

* [extruder] keeps the physical ExtruderStepper. [extruder1..3] consume, and
  hide, their repeated stepper options, so they are a heater and a motion
  queue with no stepper of their own. Their `extruder_stepper` attribute is
  the shared one -- which is the physical truth, and what AFC's direct
  extruder moves need.
* Activating an extruder (ACTIVATE_EXTRUDER, or AFC's direct set_extruder)
  syncs the shared stepper to that extruder's motion queue, at the
  toolhead's E, and installs that extruder's pressure advance.
* Pressure advance stays per logical extruder: SET_PRESSURE_ADVANCE
  EXTRUDER=extruderN (and the bare form, for the active one) stores the value
  for that extruder and applies it to the motor only while that extruder
  drives it. `printer.extruderN.pressure_advance` reports each one's own.
* find_past_position() answers for an extruder only from the motor while the
  motor follows it; otherwise its last commanded position.
* `extruder1..3` are aliases of the motor's enable line, so stepper-enable
  lookups by extruder name (AFC does them) keep working.

Remove the [ff_extruder] section and Klipper is back to its own behaviour on
the next restart.
"""

import logging

import kinematics.extruder as klipper_extruder


# Options a stepper would consume. A logical extruder reads them (so
# check_unused_options() accepts FlashForge's repeated settings) but builds
# nothing from them.
_LOGICAL_STEPPER_OPTIONS = (
    'step_pin', 'dir_pin', 'enable_pin', 'microsteps', 'gear_ratio',
    'rotation_distance', 'full_steps_per_rotation', 'step_pulse_duration',
)

# What PrinterExtruder checks to decide whether to build an ExtruderStepper.
_STEPPER_TRIGGER_OPTIONS = frozenset((
    'step_pin', 'dir_pin', 'rotation_distance'))

SHARED_NAME = 'extruder'
DEFAULT_SMOOTH_TIME = 0.040

# The adapter bound to the running Printer. Klipper's RESTART rebuilds the
# Printer without re-importing modules, so the class patches below outlive
# it; they act only while this names the Printer they are called for.
_adapter = None
_patched = False


def _active_for(printer):
    adapter = _adapter
    if adapter is not None and adapter.printer is printer:
        return adapter
    return None


class _LogicalExtruderConfig:
    """Config proxy that suppresses only the physical stepper."""

    def __init__(self, config):
        self._config = config

    def get(self, option, *args, **kwargs):
        if option in _STEPPER_TRIGGER_OPTIONS:
            self._config.get(option, None)      # mark as consumed
            return None
        return self._config.get(option, *args, **kwargs)

    def __getattr__(self, name):
        return getattr(self._config, name)


def _install_patches():
    global _patched
    if _patched:
        return
    printer_extruder = klipper_extruder.PrinterExtruder
    extruder_stepper = klipper_extruder.ExtruderStepper
    for cls, attr in ((printer_extruder, '__init__'),
                      (printer_extruder, 'get_status'),
                      (printer_extruder, 'find_past_position'),
                      (extruder_stepper, 'cmd_default_SET_PRESSURE_ADVANCE'),
                      (extruder_stepper, 'cmd_SET_PRESSURE_ADVANCE'),
                      (extruder_stepper, '_set_pressure_advance')):
        if not hasattr(cls, attr):
            raise RuntimeError("incompatible Klipper: %s.%s missing"
                               % (cls.__name__, attr))

    orig_init = printer_extruder.__init__
    orig_status = printer_extruder.get_status
    orig_past = printer_extruder.find_past_position
    orig_default_pa = extruder_stepper.cmd_default_SET_PRESSURE_ADVANCE
    orig_pa = extruder_stepper.cmd_SET_PRESSURE_ADVANCE

    def init(self, config, extruder_num):
        adapter = _active_for(config.get_printer())
        if adapter is None or config.get_name() == SHARED_NAME:
            orig_init(self, config, extruder_num)
            if adapter is not None:
                adapter.register_shared(self)
            return
        for option in _LOGICAL_STEPPER_OPTIONS:
            config.get(option, None)
        pa = config.getfloat('pressure_advance', 0., minval=0.)
        smooth = config.getfloat('pressure_advance_smooth_time',
                                 DEFAULT_SMOOTH_TIME, above=0., maxval=.200)
        orig_init(self, _LogicalExtruderConfig(config), extruder_num)
        adapter.register_logical(self, pa, smooth)

    def get_status(self, eventtime):
        adapter = _active_for(self.printer)
        if adapter is None:
            return orig_status(self, eventtime)
        return adapter.extruder_status(self, eventtime)

    def find_past_position(self, print_time):
        adapter = _active_for(self.printer)
        if adapter is None:
            return orig_past(self, print_time)
        return adapter.find_past_position(self, print_time)

    def default_pa(self, gcmd):
        adapter = _active_for(self.printer)
        if adapter is None:
            return orig_default_pa(self, gcmd)
        active = self.printer.lookup_object('toolhead').get_extruder()
        adapter.cmd_logical_pa(active.get_name(), gcmd)

    def named_pa(self, gcmd):
        adapter = _active_for(self.printer)
        if adapter is None or self is not adapter.stepper:
            return orig_pa(self, gcmd)
        # EXTRUDER=extruder names the logical T0, not the motor.
        adapter.cmd_logical_pa(self.name, gcmd)

    printer_extruder.__init__ = init
    printer_extruder.get_status = get_status
    printer_extruder.find_past_position = find_past_position
    extruder_stepper.cmd_default_SET_PRESSURE_ADVANCE = default_pa
    extruder_stepper.cmd_SET_PRESSURE_ADVANCE = named_pa
    _patched = True


class FFExtruder:
    def __init__(self, config):
        global _adapter
        self.printer = config.get_printer()
        self.gcode = self.printer.lookup_object('gcode')
        if self.printer.lookup_object('toolhead', None) is not None:
            raise config.error(
                "[ff_extruder] loaded after toolhead; the shared-stepper "
                "adapter must be configured before extruders are created")
        if _active_for(self.printer) is not None:
            raise config.error("only one [ff_extruder] section is allowed")
        try:
            _install_patches()
        except RuntimeError as e:
            raise config.error("[ff_extruder] %s" % (e,))
        self.shared = None          # the PrinterExtruder owning the motor
        self.stepper = None         # its ExtruderStepper
        self.logical = {}           # name -> PrinterExtruder
        self.pa = {}                # name -> [pressure_advance, smooth_time]
        _adapter = self
        self.printer.register_event_handler('klippy:connect',
                                            self._handle_connect)
        self.printer.register_event_handler('extruder:activate_extruder',
                                            self._handle_activate)
        logging.info("ff_extruder: shared-stepper adapter installed")

    # -- construction (called from the patched PrinterExtruder.__init__) ---
    def register_shared(self, extruder):
        if extruder.extruder_stepper is None:
            raise self.printer.config_error(
                "[ff_extruder] [%s] has no stepper to share" % SHARED_NAME)
        self.shared = extruder
        self.stepper = extruder.extruder_stepper
        self.stepper.motion_queue = extruder.get_name()
        self.pa[extruder.get_name()] = [self.stepper.config_pa,
                                        self.stepper.config_smooth_time]

    def register_logical(self, extruder, pa, smooth):
        name = extruder.get_name()
        if self.stepper is None:
            raise self.printer.config_error(
                "[ff_extruder] [%s] must exist before [%s]"
                % (SHARED_NAME, name))
        extruder.extruder_stepper = self.stepper
        self.logical[name] = extruder
        self.pa[name] = [pa, smooth]
        self.gcode.register_mux_command(
            "SET_PRESSURE_ADVANCE", "EXTRUDER", name,
            lambda gcmd, name=name: self.cmd_logical_pa(name, gcmd),
            desc="Set pressure advance parameters")
        stepper_enable = self.printer.lookup_object('stepper_enable', None)
        lines = getattr(stepper_enable, 'enable_lines', None)
        if lines is not None and SHARED_NAME in lines:
            lines.setdefault(name, lines[SHARED_NAME])

    # -- following the active extruder -------------------------------------
    def _handle_connect(self):
        if self.stepper is None:
            raise self.printer.config_error(
                "[ff_extruder] no [%s] section" % SHARED_NAME)
        self._sync(self.printer.lookup_object('toolhead').get_extruder())

    def _handle_activate(self):
        self._sync(self.printer.lookup_object('toolhead').get_extruder())

    def _sync(self, extruder):
        name = extruder.get_name()
        if name not in self.pa or self.stepper.motion_queue == name:
            return
        toolhead = self.printer.lookup_object('toolhead')
        toolhead.flush_step_generation()
        # The toolhead's E, not extruder.last_position: AFC activates with
        # set_extruder(extruder, 0.), and the next move starts from there.
        epos = toolhead.get_position()[3]
        self.stepper.stepper.set_position([epos, 0., 0.])
        self.stepper.stepper.set_trapq(extruder.get_trapq())
        self.stepper.motion_queue = name
        pa, smooth = self.pa[name]
        self.stepper._set_pressure_advance(pa, smooth)
        logging.info("ff_extruder: motor follows %s (E %.3f, PA %.6f/%.3f)",
                     name, epos, pa, smooth)

    # -- per-extruder state --------------------------------------------------
    def cmd_logical_pa(self, name, gcmd):
        if name not in self.pa:
            raise gcmd.error("Active extruder does not have a stepper")
        cur_pa, cur_smooth = self.pa[name]
        pa = gcmd.get_float('ADVANCE', cur_pa, minval=0.)
        smooth = gcmd.get_float('SMOOTH_TIME', cur_smooth,
                                minval=0., maxval=.200)
        self.pa[name] = [pa, smooth]
        if self.stepper.motion_queue == name:
            self.stepper._set_pressure_advance(pa, smooth)
        msg = ("pressure_advance: %.6f\n"
               "pressure_advance_smooth_time: %.6f" % (pa, smooth))
        self.printer.set_rollover_info(name, "%s: %s" % (name, msg))
        gcmd.respond_info(msg, log=False)

    def extruder_status(self, extruder, eventtime):
        sts = extruder.heater.get_status(eventtime)
        sts['can_extrude'] = extruder.heater.can_extrude
        pa, smooth = self.pa.get(extruder.get_name(), (0., 0.))
        sts['pressure_advance'] = pa
        sts['smooth_time'] = smooth
        sts['motion_queue'] = (self.stepper.motion_queue
                               if extruder is self.shared else None)
        return sts

    def find_past_position(self, extruder, print_time):
        if self.stepper.motion_queue == extruder.get_name():
            return self.stepper.find_past_position(print_time)
        return extruder.last_position

    def get_status(self, eventtime):
        return {
            'shared_extruder': SHARED_NAME,
            'motion_queue': (self.stepper.motion_queue
                             if self.stepper is not None else None),
        }


def load_config(config):
    return FFExtruder(config)
