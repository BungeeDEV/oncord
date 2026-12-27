# SPDX-License-Identifier: GPL-3.0-or-later
"""BetterFolders: the switch, and that its options reach native-state.txt in the form native.c reads."""

import pathlib
import sys

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[2] / "tests"))
from native_c import function, run

from parity_common import P, oncord, set_setting, turn_on

SRC = pathlib.Path(__file__).with_name("native.c").read_text(encoding="utf-8")


def test_slide():
    """The bar's width on its way, turned round half open, and at once without a timer."""
    code = (
        r"""
#include <assert.h>
typedef void (*tick)(void);
static long long now = 1000;
static int drawn, no_timer, bar_pointed;
static tick next;
static long long oncord_now_ms(void) { return now; }
static int rd_after(int ms, tick fn) { return no_timer ? -1 : (now += ms, next = fn, 0); }
static void bar_redraw(void) { drawn++; }
"""
        + SRC[SRC.index("static int bar_wide;") : SRC.index("static int bar_pointed;")]
        + function(SRC, "bar_step")
        + function(SRC, "bar_set")
        + r"""
static int go(void) {   // to the end, never back
    int n = 0;
    float to = (float)bar_wide;
    while (next) {
        tick fn = next;
        float was = bar_slide.part;
        next = 0, fn();
        assert(bar_slide.part >= 0 && bar_slide.part <= 1 && (to > 0 ? bar_slide.part >= was : bar_slide.part <= was));
        assert(++n < 100);
    }
    return n;
}
int main(void) {
    bar_set(1, 0);
    assert(bar_slide.part == 1 && !bar_slide.since && next == bar_redraw && go() == 1);
    bar_set(0, 1);
    assert(bar_slide.part == 1 && bar_slide.since && go() > 10 && bar_slide.part == 0 && !bar_slide.since);
    bar_set(1, 1);
    for (int i = 0; i < 5; i++) next();
    float half = bar_slide.part;
    assert(half > 0 && half < 1);
    bar_set(0, 1);
    assert(bar_slide.part == half && go() && bar_slide.part == 0);
    bar_set(1, 1), now += 100000;   // a long pause
    assert(go() == 1 && bar_slide.part == 1);
    next = 0, no_timer = 1;
    bar_set(0, 1);
    assert(bar_slide.part == 0 && !bar_slide.since && !next);
    return 0;
}
"""
    )
    run(code)


def test_parity_better_folders():
    N = "BetterFolders"
    bf = P[N]
    turn_on(N)
    assert list(bf.SETTINGS.defs)[:3] == ["sidebar", "sidebarAnim", "closeOthers"]
    d = bf.SETTINGS.defs["closeOthers"]
    assert d["type"] == "bool" and d["default"] is True
    assert d["description"] == "Closes the other folders when you open one"
    assert bf.SETTINGS.store.closeOthers is True

    bar = bf.SETTINGS.defs["sidebar"]
    assert bar["type"] == "bool" and bf.SETTINGS.store.sidebar is True
    assert bar["label"] == "Show an open folder's servers in their own bar"

    more = ("sidebarAnim", "closeAllFolders", "closeAllHomeButton", "closeServerFolder", "forceOpen")
    assert not any(bf.SETTINGS.defs[key]["default"] for key in more), "off at first, as in Vencord"

    # the line native.c looks for: "%BetterFolders<TAB>closeOthers<TAB>bool<TAB>1"
    def state_line():
        for plugin, key, typ, value, *_ in oncord.plugin_setting_rows():
            if plugin == N and key == "closeOthers":
                return "\t".join(["%" + plugin, key, typ, str((1 if value else 0) if typ == "bool" else value)])

    assert state_line() == "%BetterFolders\tcloseOthers\tbool\t1"
    set_setting(N, "closeOthers", "on")
    assert bf.SETTINGS.store.closeOthers is True and state_line() == "%BetterFolders\tcloseOthers\tbool\t1"
    oncord.set_plugin_setting(N, "sidebar", "0")
    assert bf.SETTINGS.store.sidebar is False and bf.SETTINGS.store.closeOthers is True
    oncord.set_plugin_setting(N, "closeOthers", "0")
    assert bf.SETTINGS.store.closeOthers is False
    print("BetterFolders parity ok")


if __name__ == "__main__":
    test_slide()
    test_parity_better_folders()
