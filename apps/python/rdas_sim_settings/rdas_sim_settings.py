# -*- coding: utf-8 -*-
"""
RDAS Sim Settings — companion settings panel for the RDAS Sim display app
==========================================================================
A small plain panel that controls the RDAS Sim display: which screen it
shows, its size, and its brightness. Changes are written to the shared
state file (apps/python/rdas_sim/rdas_state.txt) and the display app
picks them up live — no restart needed.

This app never touches the radar itself; it only edits display settings.
(The parked demo animation is built into the display — no setting needed.)

NOTE: Assetto Corsa's embedded Python is 3.3 — NO f-strings.
"""

import ac
import os

APP_NAME = "RDAS Sim Settings"
APP_DIR = os.path.dirname(__file__)
# Shared state file lives in the display app's folder.
STATE_FILE = os.path.normpath(os.path.join(APP_DIR, "..", "rdas_sim", "rdas_state.txt"))

SCALE_MIN, SCALE_MAX, SCALE_STEP = 0.3, 2.0, 0.1
BRIGHT_MIN, BRIGHT_MAX, BRIGHT_STEP = 0.3, 1.0, 0.1

WIN_W, WIN_H = 300, 240
# Dark, mostly opaque panel: readable over bright track scenery.
BG_COLOR = (0.02, 0.025, 0.03)
BG_OPACITY = 0.95

SCREEN_NAMES = {1: "Distance ▸", 2: "Rocket ▸", 3: "Battery ▸"}

# --- current values (mirror of the shared state) ---
screen_mode = 2
cur_scale = 1.0
brightness = 1.0
last_state_mtime = None

app_window = None
lbl_size_val = lbl_bright_val = None
btn_screen = None
btn_sdn = btn_sup = btn_bdn = btn_bup = btn_reset = None


# ============================================================
# SHARED STATE (read-merge-write: we must preserve keys we don't own)
# ============================================================
def _state_mtime():
    try:
        return os.path.getmtime(STATE_FILE)
    except Exception:
        return None


def load_state():
    """Reads the shared key=value state (screen/scale/brightness)."""
    global screen_mode, cur_scale, brightness
    try:
        with open(STATE_FILE) as f:
            lines = f.read().strip().splitlines()
    except Exception:
        return
    for line in lines:
        try:  # per-line: one corrupt key must not block the rest
            if "=" not in line:
                continue
            k, v = line.split("=", 1)
            k, v = k.strip(), v.strip()
            if k == "screen":
                s = int(v)
                if 1 <= s <= 3:
                    screen_mode = s
            elif k == "scale":
                sc = float(v)
                if SCALE_MIN <= sc <= SCALE_MAX:
                    cur_scale = sc
            elif k == "brightness":
                b = float(v)
                if BRIGHT_MIN <= b <= BRIGHT_MAX:
                    brightness = b
        except Exception:
            continue


def save_state():
    global last_state_mtime
    try:
        with open(STATE_FILE, "w") as f:
            f.write("screen={0}\n".format(screen_mode))
            f.write("scale={0:.2f}\n".format(cur_scale))
            f.write("brightness={0:.2f}\n".format(brightness))
        last_state_mtime = _state_mtime()
    except Exception as e:
        ac.console("RDAS Settings: state write failed ({0})".format(e))


def poll_state():
    """If the display app rewrote the state (e.g. mode change), re-sync."""
    global last_state_mtime
    m = _state_mtime()
    if m is None or m == last_state_mtime:
        return
    load_state()
    last_state_mtime = m
    _refresh_labels()


# ============================================================
# UI HELPERS / HANDLERS
# ============================================================
def _set_text(lbl, text):
    if lbl is None:
        return
    try:
        ac.setText(lbl, text)
    except Exception:
        pass


def _refresh_labels():
    _set_text(lbl_size_val, "{0}%".format(int(cur_scale * 100 + 0.5)))
    _set_text(lbl_bright_val, "{0}%".format(int(brightness * 100 + 0.5)))
    _set_text(btn_screen, SCREEN_NAMES.get(screen_mode, SCREEN_NAMES[2]))


def onScreenClicked(*args):
    """Cycle the display screen: Distance -> Auto -> Battery -> Distance."""
    global screen_mode
    screen_mode = screen_mode % 3 + 1
    _refresh_labels()
    save_state()


def onScaleUp(*args):
    global cur_scale
    cur_scale = min(SCALE_MAX, round(cur_scale + SCALE_STEP, 2))
    _refresh_labels()
    save_state()


def onScaleDown(*args):
    global cur_scale
    cur_scale = max(SCALE_MIN, round(cur_scale - SCALE_STEP, 2))
    _refresh_labels()
    save_state()


def onBrightUp(*args):
    global brightness
    brightness = min(BRIGHT_MAX, round(brightness + BRIGHT_STEP, 2))
    _refresh_labels()
    save_state()


def onBrightDown(*args):
    global brightness
    brightness = max(BRIGHT_MIN, round(brightness - BRIGHT_STEP, 2))
    _refresh_labels()
    save_state()


def onResetClicked(*args):
    """Back to out-of-box display settings (keeps the current screen)."""
    global cur_scale, brightness
    cur_scale = 1.0
    brightness = 1.0
    _refresh_labels()
    save_state()


# ============================================================
# AC APP LIFECYCLE
# ============================================================
def acMain(ac_version):
    global app_window, lbl_size_val, lbl_bright_val, btn_screen
    global btn_sdn, btn_sup, btn_bdn, btn_bup, btn_reset
    global last_state_mtime
    load_state()
    last_state_mtime = _state_mtime()
    try:
        app = ac.newApp(APP_NAME)
        app_window = app
        ac.setSize(app, WIN_W, WIN_H)
        ac.setBackgroundColor(app, *BG_COLOR)
        ac.setBackgroundOpacity(app, BG_OPACITY)

        listener = ("addOnClickedListener" if hasattr(ac, "addOnClickedListener")
                    else "addOnButtonClickedListener")

        def _button(label, handler, x, y, w, h):
            btn = ac.addButton(app, label)
            getattr(ac, listener)(btn, handler)
            ac.setPosition(btn, x, y)
            ac.setSize(btn, w, h)
            return btn

        def _label(text, x, y, w, h):
            lbl = ac.addLabel(app, text)
            ac.setPosition(lbl, x, y)
            ac.setSize(lbl, w, h)
            return lbl

        _label("DISPLAY", 20, 24, 120, 22)

        _label("Mode", 20, 56, 90, 22)
        btn_screen = _button(SCREEN_NAMES[screen_mode], onScreenClicked,
                             150, 54, 120, 26)

        _label("Size", 20, 92, 90, 22)
        btn_sdn = _button("-", onScaleDown, 150, 90, 30, 26)
        lbl_size_val = _label("100%", 185, 92, 50, 22)
        btn_sup = _button("+", onScaleUp, 240, 90, 30, 26)

        _label("Brightness", 20, 127, 90, 22)
        btn_bdn = _button("-", onBrightDown, 150, 125, 30, 26)
        lbl_bright_val = _label("100%", 185, 127, 50, 22)
        btn_bup = _button("+", onBrightUp, 240, 125, 30, 26)

        btn_reset = _button("RESET DEFAULTS", onResetClicked, 20, 172, 140, 26)

        _label("Applies live to the RDAS Sim display app.", 20, 212, 270, 20)

        _refresh_labels()
    except Exception as e:
        ac.console("RDAS Settings: init failed: {0}".format(e))
    return APP_NAME


def acUpdate(deltaT):
    try:
        # AC restores its default window background after a drag operation.
        # Reassert our styling each update so it remains dark after movement.
        if app_window is not None:
            ac.setBackgroundColor(app_window, *BG_COLOR)
            ac.setBackgroundOpacity(app_window, BG_OPACITY)
        poll_state()
    except Exception:
        pass


def acShutdown():
    ac.console("RDAS Sim Settings: shutdown")
