"""AFC's tool swap must not refresh the saved G-code E base.

AfcToolchanger.tool_swap() copies gcode_move.base_position into AFC's saved
base after the swap, to pick up the new head's X/Y/Z. Activating the new
extruder has just set the base E to that extruder's own position, and
restore_pos() already carries E across the swap by adding the difference to
the base E saved before it -- so copying E too counted the difference twice.
On hardware: base E 260466.55 against an extruder at 130278.28, and every
absolute-E (M82) move after a manual tool change was off by 130188 mm.

AFC is a pinned upstream tarball, not in this checkout, so this checks the
patch and its wiring; the build fails if the patch stops applying.
"""

import re

from lib.paths import ROOT

AFC = ROOT / "pkgs" / "afc"
PATCH = AFC / "base-position-e.patch"


def _hunk_lines(prefix):
    return [line[1:].strip() for line in PATCH.read_text().splitlines()
            if line.startswith(prefix) and not line.startswith(prefix * 3)]


def test_patch_refreshes_only_xyz_of_the_saved_base():
    removed = [l for l in _hunk_lines("-") if not l.startswith("#")]
    added = [l for l in _hunk_lines("+") if not l.startswith("#")]
    assert removed == [
        "self.afc.base_position   = list(self.afc.gcode_move.base_position)"]
    assert added == [
        "self.afc.base_position[:3] = self.afc.gcode_move.base_position[:3]"]
    assert "+++ b/extras/AFC_Toolchanger.py" in PATCH.read_text()


def test_the_build_applies_the_patch_and_fails_when_it_does_not():
    build = (AFC / "build.sh").read_text()
    assert re.search(r'patch -p1 --forward --directory="\$_src"\s*<\s*'
                     r'"\$PKG_DIR/base-position-e\.patch"\s*\\\s*\n\s*'
                     r'\|\| pkg_die', build)
    # Before the files are staged, or the unpatched module ships.
    assert build.index("base-position-e.patch\"") < build.index("pkg_stage")


def test_the_patch_moves_the_package_revision_and_the_cache():
    conf = (AFC / "pkg.conf").read_text()
    assert 'PKG_RELEASE="$(pkg_release_stamp)"' in conf
    assert re.search(r'PKG_STAMP_EXTRA=.*\*\.patch', conf)


def test_restore_arithmetic_with_the_logged_numbers():
    """AFC.restore_pos: base = saved base; base E += last E - saved last E."""
    saved_base_e, saved_last_e = 90., 90.
    activated_e = 130278.276415      # Klipper's ACTIVATE: base E = last E

    def restore(swap_base_e):
        return swap_base_e + (activated_e - saved_last_e)

    # Unpatched: tool_swap overwrote the saved base E with the activated one.
    assert round(restore(activated_e), 5) == 260466.55283
    # Patched: the saved base E survives and the G-code E is unchanged.
    base_e = restore(saved_base_e)
    assert activated_e - base_e == saved_last_e - saved_base_e
