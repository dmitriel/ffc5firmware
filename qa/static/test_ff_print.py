"""Creator 5 print-file metadata tests."""

import importlib.util

import pytest

from lib.paths import ROOT


MODULE = (ROOT / "pkgs" / "klipper" / "payload" / "klipper" /
          "klippy" / "extras" / "ff_print.py")


def _load_module():
    spec = importlib.util.spec_from_file_location("ff_print_test", MODULE)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_automatic_prime_tower_brim_is_resolved_from_moves(tmp_path):
    gcode = tmp_path / "automatic-brim.gcode"
    gcode.write_text(
        """T0
;TYPE:Prime tower
G1 X9.645 Y195.626
G1 X37.645
G1 Y222.646
G1 X9.645
G1 Y195.626
; WIPE_TOWER_BRIM_START
G1 X9.199 Y195.180
G1 X38.091
G1 Y223.092
G1 X7.413 Y193.394
G1 X39.877
G1 Y224.878
G1 X7.413
G1 Y193.394
; WIPE_TOWER_BRIM_END
; wipe_tower_x = 16.4744
; wipe_tower_y = 221.74
; prime_tower_width = 28
; prime_tower_brim_width = -1
; wipe_tower_rotation_angle = 0
""",
        encoding="utf-8")

    metadata = _load_module()._parse_metadata(str(gcode))

    assert metadata["prime_tower_brim"] == pytest.approx(2.232)
    assert metadata["prime_tower_outer_min_x"] == pytest.approx(7.413)
    assert metadata["prime_tower_outer_max_x"] == pytest.approx(39.877)
    assert metadata["prime_tower_outer_min_y"] == pytest.approx(193.394)
    assert metadata["prime_tower_outer_max_y"] == pytest.approx(224.878)


OBJECTS = """; HEADER_BLOCK_START
; EXECUTABLE_BLOCK_START
EXCLUDE_OBJECT_DEFINE NAME=cube_id_0_copy_0 CENTER=100,100 POLYGON=[[90,90],[110,90],[110,110],[90,110]]
EXCLUDE_OBJECT_DEFINE NAME=cone_id_1_copy_0 CENTER=150,60 POLYGON=[[140,50],[160,50],[160,70],[140,70]]
M140 S60
T0
;HEIGHT:0.2
EXCLUDE_OBJECT_START NAME=cube_id_0_copy_0
"""


def test_the_files_object_definitions_are_collected(tmp_path):
    gcode = tmp_path / "objects.gcode"
    gcode.write_text(OBJECTS, encoding="utf-8")
    metadata = _load_module()._parse_metadata(str(gcode))
    assert [d.split()[1] for d in metadata["object_defines"]] == [
        "NAME=cube_id_0_copy_0", "NAME=cone_id_1_copy_0"]


class _Gcode:
    def __init__(self):
        self.commands, self.scripts = {}, []

    def register_command(self, name, func, desc=None):
        self.commands[name] = func

    def run_script_from_command(self, script):
        self.scripts.append(script)


class _Gcmd:
    def __init__(self):
        self.info = []

    def respond_info(self, msg):
        self.info.append(msg)


def _ff_print(objects_known):
    from types import SimpleNamespace
    gcode = _Gcode()
    exclude = SimpleNamespace(objects=[{"name": n} for n in objects_known])
    printer = SimpleNamespace(
        get_reactor=lambda: None,
        lookup_object=lambda name, default=None: {
            "gcode": gcode, "exclude_object": exclude}.get(name, default),
        register_event_handler=lambda *a: None)
    config = SimpleNamespace(get_printer=lambda: printer,
                             get=lambda o, d=None: d,
                             getlist=lambda o, d=None: d,
                             getfloat=lambda o, d=None, **k: d)
    obj = _load_module().FFPrint(config)
    return obj, gcode


def test_objects_are_defined_ahead_of_the_file_for_the_mesh(tmp_path):
    gcode_file = tmp_path / "objects.gcode"
    gcode_file.write_text(OBJECTS, encoding="utf-8")
    obj, gcode = _ff_print([])
    obj.metadata = _load_module()._parse_metadata(str(gcode_file))
    gcmd = _Gcmd()
    gcode.commands["FF_PRINT_DEFINE_OBJECTS"](gcmd)
    assert len(gcode.scripts) == 2
    assert gcode.scripts[0].startswith(
        "EXCLUDE_OBJECT_DEFINE NAME=cube_id_0_copy_0")
    assert "2 object(s)" in gcmd.info[0]


def test_objects_the_file_already_defined_are_left_alone(tmp_path):
    gcode_file = tmp_path / "objects.gcode"
    gcode_file.write_text(OBJECTS, encoding="utf-8")
    obj, gcode = _ff_print(["CUBE_ID_0_COPY_0"])
    obj.metadata = _load_module()._parse_metadata(str(gcode_file))
    gcode.commands["FF_PRINT_DEFINE_OBJECTS"](_Gcmd())
    assert gcode.scripts == []


def test_a_file_without_objects_meshes_the_whole_bed():
    obj, gcode = _ff_print([])
    gcmd = _Gcmd()
    gcode.commands["FF_PRINT_DEFINE_OBJECTS"](gcmd)
    assert gcode.scripts == [] and "whole bed" in gcmd.info[0]


class _SoakReactor:
    """monotonic()/pause() over a fake clock; records every wake-up asked."""
    def __init__(self, shutdown_after=None):
        self.now = 100.
        self.pauses = []
        self.shutdown_after = shutdown_after

    def monotonic(self):
        return self.now

    def pause(self, waketime):
        self.pauses.append(waketime - self.now)
        self.now = waketime
        return waketime


class _SoakGcmd(_Gcmd):
    def __init__(self, seconds):
        super().__init__()
        self.seconds = seconds

    def get_float(self, name, default=None, minval=None):
        assert name == "SECONDS"
        return float(self.seconds)

    def error(self, msg):
        return RuntimeError(msg)


def _soak(seconds, shutdown_after=None):
    from types import SimpleNamespace
    gcode = _Gcode()
    reactor = _SoakReactor()
    waited = []
    toolhead = SimpleNamespace(wait_moves=lambda: waited.append(reactor.now))
    printer = SimpleNamespace(
        get_reactor=lambda: reactor,
        lookup_object=lambda name, default=None: {
            "gcode": gcode, "toolhead": toolhead}.get(name, default),
        register_event_handler=lambda *a: None,
        is_shutdown=lambda: (shutdown_after is not None
                             and len(reactor.pauses) >= shutdown_after))
    config = SimpleNamespace(get_printer=lambda: printer,
                             get=lambda o, d=None: d,
                             getlist=lambda o, d=None: d,
                             getfloat=lambda o, d=None, **k: d)
    _load_module().FFPrint(config)
    gcmd = _SoakGcmd(seconds)
    return gcode.commands["FF_SOAK"], gcmd, reactor, waited


def test_soak_waits_the_full_time_in_short_reactor_pauses():
    # The regression: G4 P1200000 froze the host for 7-45 s in one call,
    # lost the MCUs' clock wraps and tripped verify_heater on extruder3.
    cmd, gcmd, reactor, waited = _soak(1200)
    cmd(gcmd)
    assert waited == [100.]                     # queued moves finish first
    assert sum(reactor.pauses) == pytest.approx(1200.)
    # Every pause well under the 600 MHz mainboard's 7.16 s clock wrap.
    assert max(reactor.pauses) <= 1.0
    assert "1200 s" in gcmd.info[0]


def test_soak_ends_on_shutdown():
    cmd, gcmd, reactor, _ = _soak(1200, shutdown_after=3)
    with pytest.raises(RuntimeError, match="shut down"):
        cmd(gcmd)
    assert len(reactor.pauses) == 3


def test_zero_soak_does_nothing():
    cmd, gcmd, reactor, waited = _soak(0)
    cmd(gcmd)
    assert reactor.pauses == [] and waited == [] and gcmd.info == []


def test_start_print_soaks_with_ff_soak_not_a_long_dwell():
    cfg = (ROOT / "pkgs" / "klipper-config" / "payload" / "config" /
           "ff-print-macros.cfg").read_text(encoding="utf-8")
    start = cfg[cfg.index("[gcode_macro START_PRINT]"):]
    start = start[:start.index("\n[", 1)]
    assert "FF_SOAK SECONDS={soak}" in start
    assert "soak * 1000" not in start


# --- The streamed prime-tower scan -----------------------------------------
#
# The regression: a single-tool print whose Orca footer still names a tower
# (wipe_tower_x/y) but whose moves print none sent both streaming fallbacks
# to the end of the file, twice. On the printer that froze the reactor for
# 7.5 s, past the 600 MHz mainboard's 7.16 s clock wrap, and the next command
# shut the MCU down with "Timer too close".

FOOTER = """; wipe_tower_x = 165
; wipe_tower_y = 245
; prime_tower_width = 28
; prime_tower_brim_width = 5
; wipe_tower_rotation_angle = 0
"""

TOWER = """;TYPE:Prime tower
G1 X9.645 Y195.626
G1 X37.645
G1 Y222.646
G1 X9.645
G1 Y195.626
; WIPE_TOWER_BRIM_START
G1 X7.413 Y193.394
G1 X39.877
G1 Y224.878
G1 X7.413
G1 Y193.394
; WIPE_TOWER_BRIM_END
"""


def _moves(count):
    return "".join("G1 X%d.123 Y%d.456 E0.04321\n" % (i % 200, i % 180)
                   for i in range(count))


def _counting_pause():
    calls = []
    return calls, lambda: calls.append(1)


def test_a_tower_named_only_in_the_footer_stops_at_the_second_layer(
        tmp_path):
    # Past the head buffer, so the stream runs; the decoy tower on layer 3
    # proves the scan never got that far.
    gcode = tmp_path / "single-tool.gcode"
    gcode.write_text("T2\n;LAYER_CHANGE\n;HEIGHT:0.25\n" + _moves(20000)
                     + ";LAYER_CHANGE\n" + _moves(20000)
                     + ";LAYER_CHANGE\n" + TOWER + _moves(20000) + FOOTER,
                     encoding="utf-8")
    calls, pause = _counting_pause()

    metadata = _load_module()._parse_metadata(str(gcode), pause)

    assert metadata["prime_tower_x"] == 165.
    assert "prime_tower_depth" not in metadata
    assert metadata["prime_tower_brim"] == 5.
    # Read layer 1 only (~20000 lines), yielding as it went.
    assert 1 <= len(calls) <= 20


def test_a_tower_past_the_head_buffer_is_still_found_and_the_scan_yields(
        tmp_path):
    gcode = tmp_path / "big-first-object.gcode"
    gcode.write_text("T0\n;LAYER_CHANGE\n" + _moves(20000) + TOWER
                     + ";LAYER_CHANGE\n" + _moves(100) + FOOTER,
                     encoding="utf-8")
    module = _load_module()
    assert gcode.stat().st_size > module.HEAD_BYTES
    calls, pause = _counting_pause()

    metadata = module._parse_metadata(str(gcode), pause)

    assert metadata["prime_tower_depth"] == pytest.approx(27.02)
    assert metadata["prime_tower_width"] == pytest.approx(28.)
    assert metadata["prime_tower_center_x"] == pytest.approx(23.645)
    assert len(calls) >= 1


def test_a_disabled_tower_is_never_streamed_for(tmp_path):
    gcode = tmp_path / "no-tower.gcode"
    gcode.write_text("T0\n;LAYER_CHANGE\n" + _moves(20000) + TOWER
                     + FOOTER + "; enable_prime_tower = 0\n",
                     encoding="utf-8")
    calls, pause = _counting_pause()

    metadata = _load_module()._parse_metadata(str(gcode), pause)

    assert calls == []
    assert "prime_tower_depth" not in metadata


def test_a_file_without_layer_markers_is_scanned_only_up_to_the_cap(
        tmp_path, monkeypatch):
    module = _load_module()
    monkeypatch.setattr(module, "SCAN_MAX_BYTES", 64 * 1024)
    monkeypatch.setattr(module, "SCAN_YIELD_LINES", 100)
    gcode = tmp_path / "no-markers.gcode"
    gcode.write_text("T0\n" + _moves(20000) + TOWER + FOOTER,
                     encoding="utf-8")
    calls, pause = _counting_pause()

    metadata = module._parse_metadata(str(gcode), pause)

    assert "prime_tower_depth" not in metadata
    # 64 KiB is ~2300 of these lines: stopped there, not at line 20000.
    assert len(calls) < 30


def test_print_start_reads_the_file_with_the_reactor_running():
    from types import SimpleNamespace
    pauses = []
    reactor = SimpleNamespace(NOW=0., pause=lambda t: pauses.append(t))
    obj = SimpleNamespace(reactor=reactor)
    _load_module().FFPrint._yield(obj)
    assert pauses == [0.]
    src = MODULE.read_text(encoding="utf-8")
    assert "_parse_metadata(path, self._yield)" in src


# --- G4: long dwells keep the reactor running --------------------------------

class _RegisteringGcode(_Gcode):
    """register_command returns the handler it replaces, like klippy's."""
    def register_command(self, name, func, desc=None):
        previous = self.commands.get(name)
        if func is None:
            self.commands.pop(name, None)
        else:
            self.commands[name] = func
        return previous


class _DwellGcmd(_SoakGcmd):
    def __init__(self, ms):
        super().__init__(0)
        self.ms = ms

    def get_float(self, name, default=None, minval=None):
        assert name == "P"
        return float(self.ms)


def _g4(long_dwell=None, shutdown_after=None):
    from types import SimpleNamespace
    gcode = _RegisteringGcode()
    base = []
    for name in ("G4", "SDCARD_PRINT_FILE", "M23"):
        gcode.commands[name] = (lambda n: lambda g: base.append((n, g)))(name)
    reactor = _SoakReactor()
    reactor.register_timer = lambda cb: None
    waited = []
    toolhead = SimpleNamespace(wait_moves=lambda: waited.append(reactor.now))
    handlers = {}
    printer = SimpleNamespace(
        get_reactor=lambda: reactor,
        lookup_object=lambda name, default=None: {
            "gcode": gcode, "toolhead": toolhead}.get(name, default),
        register_event_handler=lambda e, cb: handlers.__setitem__(e, cb),
        is_shutdown=lambda: (shutdown_after is not None
                             and len(reactor.pauses) >= shutdown_after),
        config_error=RuntimeError)
    config = SimpleNamespace(
        get_printer=lambda: printer, get=lambda o, d=None: d,
        getlist=lambda o, d=None: d,
        getfloat=lambda o, d=None, **k: (
            long_dwell if o == "long_dwell" and long_dwell is not None
            else d))
    _load_module().FFPrint(config)
    handlers["klippy:connect"]()
    return gcode.commands["G4"], base, reactor, waited


def test_a_short_dwell_is_the_toolheads_own():
    # Orca's G4 S0 (P absent: 0) and the clean macro's 1 s rest keep the
    # toolhead's exact, queued timing.
    for ms in (0, 500, 1000):
        g4, base, reactor, waited = _g4()
        gcmd = _DwellGcmd(ms)
        g4(gcmd)
        assert base == [("G4", gcmd)]
        assert reactor.pauses == [] and waited == []


def test_a_long_dwell_waits_in_short_reactor_pauses():
    # The regression: the toolhead's dwell() flushes a long delay in 0.5 s
    # batches without yielding, freezing the host past the 600 MHz
    # mainboard's 7.16 s clock wrap.
    g4, base, reactor, waited = _g4()
    g4(_DwellGcmd(600000))
    assert base == []
    assert waited == [100.]                     # queued moves finish first
    assert sum(reactor.pauses) == pytest.approx(600.)
    assert max(reactor.pauses) <= 1.0


def test_the_long_dwell_threshold_is_configurable():
    g4, base, reactor, _ = _g4(long_dwell=5.)
    g4(_DwellGcmd(3000))
    assert len(base) == 1 and reactor.pauses == []
    g4(_DwellGcmd(6000))
    assert len(base) == 1 and sum(reactor.pauses) == pytest.approx(6.)


def test_a_long_dwell_ends_on_shutdown():
    g4, _, reactor, _ = _g4(shutdown_after=3)
    with pytest.raises(RuntimeError, match="shut down"):
        g4(_DwellGcmd(600000))
    assert len(reactor.pauses) == 3
