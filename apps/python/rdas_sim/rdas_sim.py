# -*- coding: utf-8 -*-
"""
RDAS Simulation Tool — Assetto Corsa in-game app
=================================================
A simulated forward-looking radar display. The app finds the car directly
ahead of the player (the "radar target"), computes distance (yards) and
closing speed (mph), and renders the result on a 4-digit 7-segment style
display.

On load, a startup splash shows the RDAS brand and rdas.tech for a few
seconds before the live display appears (it always plays in full).

The display has no buttons — it is a pure screen, like the real thing.
Screens (switched from the settings app):
  1 - Distance : gap to the car ahead, in yards
  2 - Rocket   : distance at low speed, closing speed at higher speed
  3 - Battery  : simulated voltage readout

Screen, size and brightness live in the separate "RDAS Sim Settings"
app (apps/python/rdas_sim_settings/) — this display re-reads the shared
state file every tick, so settings apply live. Drag the window anywhere
to reposition; everything is remembered between sessions.

When parked with no traffic around, a demo mode animates the display
(it plays automatically — there is nothing to configure).

Works on any track, in any session with other cars. No extra mods required.

NOTE: Assetto Corsa's embedded Python is 3.3 — NO f-strings.

Install: copy this folder to
  <steam>/steamapps/common/assettocorsa/apps/python/rdas_sim/
Then enable "RDAS Sim" from the in-game app bar (right edge of screen),
or from Content Manager's app list.
"""

import ac
import acsys
import math
import os
try:
    import socket
except Exception:
    # Some embedded Pythons ship without the socket module. The display
    # must work regardless — the UDP mirror simply disables itself.
    socket = None

APP_NAME = "RDAS Sim"
APP_DIR = os.path.dirname(__file__)
STATE_FILE = os.path.join(APP_DIR, "rdas_state.txt")
TEX_PREFIX = "apps/python/rdas_sim/tex/"  # AC-root-relative (gMeter convention)

SPLASH_SECONDS = 7.0
SCALE_MIN, SCALE_MAX, SCALE_STEP = 0.3, 2.0, 0.1
BRIGHT_MIN, BRIGHT_MAX, BRIGHT_STEP = 0.3, 1.0, 0.1

BASE_W, BASE_H = 460, 220          # window size at scale 1.0

YD_PER_M = 1.09361      # metres -> yards
MPH_PER_MS = 2.23694    # metres/second -> mph

# Radar tuning — fixed factory values. User-facing tuning was removed in
# v10 (no ini file, no Content Manager settings page); the values stay
# readable here, in the open, per the project's clean-room policy.
cfg = {
    "refresh_rate_hz": "10",         # display/scan updates per second
    "max_range_yd": "278",           # maximum detection range
    "radar_half_angle_deg": "11",    # forward detection cone
    "radar_lane_width_m": "2.2",     # in-lane priority width
    "radar_max_lateral_m": "15",     # reject extreme off-axis cars at long range
    "occlusion_angle_deg": "2.5",    # nearer car on same bearing hides farther car
    "occlusion_gap_yd": "5",         # minimum gap before occlusion applies
    "target_confirm_ticks": "2",     # new lock must persist before switching
    "distance_offset_yd": "5",       # car center -> bumper gap
    "min_range_yd": "1",             # minimum displayed range
    "demo_idle_s": "5",              # parked this long before the demo plays
    "smoothing": "0.35",             # 0 = raw distance, higher = calmer
    "rel_smoothing": "0.65",         # closing-speed filter, separate from distance
    "rel_max_step_mph": "3",         # max displayed closing-speed change per tick
    "rel_clamp_mph": "60",           # raw closing speed is capped to this band
}

tick_interval = 0.1
TARGET_COAST_S = 1.0     # hold the last reading this long when a target drops
last_target_seen = -1e9  # sim_time of the last tick with a real target

time_since_tick = 0.0
sim_time = 0.0

# --- display state (persisted; shared with the RDAS Sim Settings app) ---
screen_mode = 2            # 1=Distance 2=Auto 3=Battery
cur_scale = 1.0            # live display scale
brightness = 1.0           # display brightness 0.3-1.0
demo_enabled = True        # parked animation
last_state_mtime = None    # live-reread: reload state when the file changes

indicator_until = 0.0      # dddd/rrrr/bbbb flash after mode change
splash_until = 0.0         # startup splash visible until this time
use_rel_speed = False      # auto-screen switching state

# --- latest values (for rendering between ticks) ---
cur_fvd = 278
cur_fvrs = 0
cur_vs = 0
cur_volts10 = 138
cur_has_target = False

# Heading/target memory — velocity alone is unreliable when stationary or sliding.
last_heading = (1.0, 0.0, 0.0)
locked_target_id = None
pending_target_id = None
pending_target_count = 0

smooth_dist_m = None        # distance filter state
smooth_fvrs_mph = None      # separate closing-speed filter state
no_target_since = None      # for demo mode
demo_phase = 0.0

# --- UI ---
use_textures = False
tex_h = tex_v = tex_dot = tex_splash = None
app_window = None
lbl_title = lbl_target = None


# ============================================================
# 7-SEGMENT RENDER MODEL
# ============================================================
SEG = {"A": 1, "B": 2, "C": 4, "D": 8, "E": 16, "F": 32, "G": 64}
GLYPHS = {
    "0": "ABCDEF", "1": "BC", "2": "ABDEG", "3": "ABCDG", "4": "BCFG",
    "5": "ACDFG", "6": "ACDEFG", "7": "ABC", "8": "ABCDEFG", "9": "ABCDFG",
    "d": "BCDEG", "b": "CDEFG", "r": "EG", "C": "ADEF", "n": "CEG",
    "o": "CDEG", "F": "AEFG", "-": "G",
}


def mask_of(ch):
    m = 0
    for s in GLYPHS[ch]:
        m |= SEG[s]
    return m


WEAVE3 = []  # 16-step 3-digit idle animation table (slot, seg)
for _s in range(3):
    WEAVE3.append((_s + 1, "A"))
WEAVE3.append((3, "B"))
for _s in range(4, 7):
    WEAVE3.append((3 - (_s - 4), "G"))
WEAVE3.append((1, "E"))
for _s in range(8, 11):
    WEAVE3.append(((_s - 8) + 1, "D"))
WEAVE3.append((3, "C"))
for _s in range(12, 15):
    WEAVE3.append((3 - (_s - 12), "G"))
WEAVE3.append((1, "F"))


def _num_slots(value, show_sign):
    """Digits for slots 1..3 with leading-zero blanking; returns chars."""
    v = abs(value)
    if show_sign and value < 0:
        if v >= 10:
            return ["-", str((v // 10) % 10), str(v % 10)]
        return ["", "-", str(v % 10)]
    return [str(v // 100) if v >= 100 else "",
            str((v // 10) % 10) if v >= 10 else "",
            str(v % 10)]


def compute_slots(screen, fvd, fvrs, vs, volts10, has_target, use_rel,
                  indicator_active, weave_step):
    """Pure display model — returns 4 slots of (segment_mask, dot)."""
    slots = [(0, False)] * 4
    if indicator_active:
        ch = "d" if screen == 1 else ("r" if screen == 2 else "b")
        m = mask_of(ch)
        return [(m, False)] * 4

    prefix = "d" if screen == 1 else ("r" if screen == 2 else "b")

    if not has_target and screen != 3:
        # no-target idle animation: prefix + dot in slot 0, snake in slots 1-3
        pfx = prefix if screen != 2 else ("d" if vs < 10 else "r")
        slots[0] = (mask_of(pfx), True)
        wslot, wseg = WEAVE3[weave_step % 16]
        slots[wslot] = (SEG[wseg], False)
        return slots

    slots[0] = (mask_of(prefix), True)
    if screen == 1:
        digits = _num_slots(fvd, False)
    elif screen == 2:
        digits = _num_slots(fvrs, True) if use_rel else _num_slots(fvd, False)
        if use_rel:
            slots[0] = (mask_of("r"), True)
    else:  # screen 3: b. + volts with decimal dot before last digit
        digits = _num_slots(volts10, False)
        for i in range(3):
            slots[i + 1] = (mask_of(digits[i]) if digits[i] else 0, i == 1)
        return slots
    for i in range(3):
        slots[i + 1] = (mask_of(digits[i]) if digits[i] else 0, False)
    return slots


# --- segment sprite geometry (window pixels; sprite = core + 7px glow pad) ---
GLOW_PAD = 7
SLOT_PITCH = 86
X0, Y0 = 68, 55
SEG_RECTS = {  # core rect (dx, dy, w, h) inside a digit slot
    "A": (6, 0, 52, 11), "B": (53, 5, 11, 42), "C": (53, 54, 11, 42),
    "D": (6, 97, 52, 11), "E": (0, 54, 11, 42), "F": (0, 5, 11, 42),
    "G": (6, 48, 52, 11),
}
DOT_RECT = (60, 96, 12, 12)
SPLASH_RECT = (0, 0, 460, 220)   # full-window startup splash


def draw_display():
    s = cur_scale
    pad = GLOW_PAD * s
    # AC leaves its own color modulation active; set our own every frame.
    # Brightness is applied here so every sprite dims together.
    try:
        ac.glColor4f(brightness, brightness, brightness, 1.0)
    except Exception:
        pass
    if tex_splash is not None and sim_time < splash_until:
        sx, sy, sw, sh = SPLASH_RECT
        ac.glQuadTextured(sx, sy, sw * s, sh * s, tex_splash)
        return
    screen = screen_mode
    step = int(sim_time / 0.11) % 16
    slots = compute_slots(screen, cur_fvd, cur_fvrs, cur_vs, cur_volts10,
                          cur_has_target, use_rel_speed,
                          sim_time < indicator_until, step)
    for slot_i in range(4):
        mask, dot = slots[slot_i]
        sx = (X0 + slot_i * SLOT_PITCH) * s
        for sname in "ABCDEFG":
            if mask & SEG[sname]:
                dx, dy, w, h = SEG_RECTS[sname]
                tex = tex_h if w > h else tex_v
                ac.glQuadTextured(sx + dx * s - pad, Y0 * s + dy * s - pad,
                                  w * s + 2 * pad, h * s + 2 * pad, tex)
        if dot:
            dx, dy, w, h = DOT_RECT
            ac.glQuadTextured(sx + dx * s - pad, Y0 * s + dy * s - pad,
                              w * s + 2 * pad, h * s + 2 * pad, tex_dot)


# ============================================================
# UDP DISPLAY MIRROR (v1.2)
# ============================================================
# Every radar tick the app emits one 12-byte packet to localhost carrying
# the exact segment masks on screen, so a companion bridge can forward the
# display to external hardware. Layout: bytes 0-3 "RDAS" magic, byte 4
# protocol version, byte 5 flags (bit0 splash, bit1 indicator flash,
# bit2 demo, bit3 has_target), bytes 6-9 segment masks for slots 0-3
# (bit7 = decimal dot), byte 10 brightness (3..10 = x10 percent, 0 = unset),
# byte 11 reserved zero. Nothing listening? A
# UDP send to localhost costs ~nothing and must never break the app —
# every step is guarded.
UDP_HOST = "127.0.0.1"
UDP_PORT = 41234
UDP_PROTO_VERSION = 1

# Fallback transport for embedded Pythons without the socket module:
# the packet is rewritten to a small file every tick, and the bridge
# watches the file instead of the UDP port.
RELAY_FILE = os.path.join(os.environ.get("TEMP", APP_DIR),
                          "rdas_sim_packet.bin")

udp_socket = None
udp_dead = False  # sockets unavailable -> stop retrying for the session
relay_file = None  # open handle in relay mode


def _build_udp_packet(slots, splash_active, indicator_active, demo_active,
                      has_target):
    """Pure packet builder — the 12-byte display packet described above."""
    flags = 0
    if splash_active:
        flags |= 0x01
    if indicator_active:
        flags |= 0x02
    if demo_active:
        flags |= 0x04
    if has_target:
        flags |= 0x08
    pkt = bytearray(12)
    pkt[0:4] = b"RDAS"
    pkt[4] = UDP_PROTO_VERSION
    pkt[5] = flags
    for i in range(4):
        mask, dot = slots[i]
        b = mask & 0x7F
        if dot:
            b |= 0x80
        pkt[6 + i] = b
    return bytes(pkt)


def _udp_sock():
    """Create the send socket once; if the platform has no sockets, give up
    quietly instead of paying an exception every tick."""
    global udp_socket, udp_dead
    if socket is None:
        return None  # embedded Python without the socket module
    if udp_socket is None and not udp_dead:
        try:
            udp_socket = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        except Exception:
            udp_dead = True
    return udp_socket


def _relay_write(pkt):
    """File-relay transport: rewrite the packet file in place. Used when the
    socket module is unavailable. Kept open between ticks; the bridge polls
    the file's mtime, so no other coordination is needed."""
    global relay_file
    try:
        if relay_file is None:
            relay_file = open(RELAY_FILE, "wb")
        relay_file.seek(0)
        relay_file.write(pkt)
        relay_file.truncate()
        relay_file.flush()
    except Exception:
        pass


def send_display_udp(demo_active):
    """Emit the exact slots the screen renders as one UDP packet per tick.

    While the splash is up the screen shows no digits, so the packet carries
    blank slots + the splash bit. The greeting-flash timer starts during the
    splash but only renders after it, so the flash flag reports what is
    actually visible. Fully guarded — a missing listener or a missing
    network stack must never affect the app.
    """
    try:
        splash_active = sim_time < splash_until
        indicator_active = (not splash_active) and sim_time < indicator_until
        if splash_active:
            slots = [(0, False)] * 4
        else:
            step = int(sim_time / 0.11) % 16
            slots = compute_slots(screen_mode, cur_fvd, cur_fvrs, cur_vs,
                                  cur_volts10, cur_has_target, use_rel_speed,
                                  indicator_active, step)
        pkt = bytearray(_build_udp_packet(slots, splash_active, indicator_active,
                                          demo_active, cur_has_target))
        # byte 10: brightness 3..10 (x10 percent) so the physical display
        # follows the settings app; 0 = unset (firmware uses max)
        pkt[10] = int(brightness * 10 + 0.5)
        pkt = bytes(pkt)
        sock = _udp_sock()
        if sock is not None:
            sock.sendto(pkt, (UDP_HOST, UDP_PORT))
        else:
            _relay_write(pkt)  # no sockets here — the bridge reads the file
    except Exception:
        pass


# ============================================================
# STATE
# ============================================================
def _state_mtime():
    try:
        return os.path.getmtime(STATE_FILE)
    except Exception:
        return None


def load_state():
    """State file: key=value lines (screen/scale/brightness)."""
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
    except Exception:
        pass


def poll_state():
    """Live-reread: if the settings app rewrote the state file, reload it."""
    global last_state_mtime, indicator_until
    m = _state_mtime()
    if m is None or m == last_state_mtime:
        return
    old = (screen_mode, cur_scale, brightness)
    load_state()
    last_state_mtime = m
    if screen_mode != old[0]:
        # Screen switched from the settings app: confirm on the bezel with
        # the 1 s letter flash (dddd / rrrr / bbbb).
        indicator_until = sim_time + 1.0
    if (cur_scale, brightness) != old[1:]:
        apply_layout()


# ============================================================
# LAYOUT  (chromeless: the display has no widgets, only the window)
# ============================================================
def apply_layout():
    """Resize the window for the current scale."""
    if app_window is None:
        return
    s = cur_scale
    try:
        ac.setSize(app_window, int(BASE_W * s), int(BASE_H * s))
    except Exception:
        pass


# ============================================================
# RADAR MODEL
# ============================================================
def read_car(i):
    pos = ac.getCarState(i, acsys.CS.WorldPosition)
    vel = ac.getCarState(i, acsys.CS.Velocity)
    if not pos or not vel:  # empty session slot: API returns 0 on failure
        return None, None
    return pos, vel


def _unit_xz(x, z):
    length = math.sqrt(x * x + z * z)
    if length < 0.001:
        return None
    return (x / length, z / length)


def _speed_xz(vel):
    return math.sqrt(vel[0] * vel[0] + vel[2] * vel[2])


def player_heading(p_vel):
    """
    Best available forward vector: tyre headings describe the car body even
    at zero speed; velocity is only the fallback. If AC's tyre-vector sign is
    reversed on a given build, flip it against real velocity.
    """
    global last_heading
    vectors = []
    try:
        wheels = acsys.WHEELS
        state = acsys.CS.TyreHeadingVector
        for wheel_group in ((wheels.RL, wheels.RR), (wheels.FL, wheels.FR)):
            for wheel in wheel_group:
                try:
                    vec = ac.getCarState(0, state, wheel)
                    if vec and not isinstance(vec, (int, float)):
                        unit = _unit_xz(vec[0], vec[2])
                        if unit is not None:
                            vectors.append(unit)
                except Exception:
                    pass
            if vectors:
                break
    except Exception:
        vectors = []

    if vectors:
        hx = sum(v[0] for v in vectors) / len(vectors)
        hz = sum(v[1] for v in vectors) / len(vectors)
        heading = _unit_xz(hx, hz)
        if heading is not None:
            speed = _speed_xz(p_vel)
            if speed > 2.0:
                dot = heading[0] * p_vel[0] / speed + heading[1] * p_vel[2] / speed
                if dot < 0:
                    heading = (-heading[0], -heading[1])
            last_heading = (heading[0], 0.0, heading[1])
            return last_heading

    speed = _speed_xz(p_vel)
    if speed > 0.8:
        heading = _unit_xz(p_vel[0], p_vel[2])
        if heading is not None:
            last_heading = (heading[0], 0.0, heading[1])
    return last_heading


def display_distance_m(center_dist_m):
    """Convert AC center-to-center range into bumper-to-bumper gap."""
    offset_m = float(cfg["distance_offset_yd"]) / YD_PER_M
    min_range_m = float(cfg["min_range_yd"]) / YD_PER_M
    return max(min_range_m, center_dist_m - offset_m)


def get_radar_target():
    """Stable target lock: cone filter, occlusion, priority, confirmation."""
    global locked_target_id, pending_target_id, pending_target_count
    max_range_m = float(cfg["max_range_yd"]) / YD_PER_M
    offset_m = float(cfg["distance_offset_yd"]) / YD_PER_M
    p_pos, p_vel = read_car(0)
    if p_pos is None:
        locked_target_id = None
        pending_target_id = None
        pending_target_count = 0
        return None, None, 0.0
    speed_ms = math.sqrt(p_vel[0] ** 2 + p_vel[1] ** 2 + p_vel[2] ** 2)
    hx, hy, hz = player_heading(p_vel)

    half_angle = math.radians(float(cfg["radar_half_angle_deg"]))
    cone_tan = math.tan(half_angle)
    close_lateral_allowance = float(cfg["radar_lane_width_m"])
    max_lateral_m = float(cfg["radar_max_lateral_m"])
    occlusion_angle = math.radians(float(cfg["occlusion_angle_deg"]))
    occlusion_gap_m = float(cfg["occlusion_gap_yd"]) / YD_PER_M

    raw_candidates = {}
    car_count = ac.getCarsCount()  # session's max cars; empty slots return 0s
    for i in range(1, car_count):
        try:
            t_pos, t_vel = read_car(i)
        except Exception:
            continue
        if t_pos is None:
            continue
        dx = t_pos[0] - p_pos[0]
        dz = t_pos[2] - p_pos[2]
        dist = math.sqrt(dx * dx + dz * dz)  # ground range, center-to-center
        if dist < 0.5 or dist > max_range_m + offset_m:
            continue
        forward = dx * hx + dz * hz
        if forward < 1.0:
            continue  # behind us — the radar doesn't see it
        signed_lateral = dx * (-hz) + dz * hx
        lateral = abs(signed_lateral)
        cone_lateral_limit = max(close_lateral_allowance, forward * cone_tan)
        lateral_limit = min(max_lateral_m, cone_lateral_limit)
        if lateral > lateral_limit:
            continue  # outside the usable detection corridor
        ux, uz = dx / dist, dz / dist
        rvx = p_vel[0] - t_vel[0]
        rvz = p_vel[2] - t_vel[2]
        closing_ms = rvx * ux + rvz * uz
        bearing = math.atan2(signed_lateral, forward)
        raw_candidates[i] = (dist, closing_ms, lateral, bearing)

    # A nearer car on nearly the same bearing hides traffic behind it.
    candidates = {}
    for far_id, far in raw_candidates.items():
        if far_id == locked_target_id:
            # The locked target is never occluded — this keeps the display
            # stable while a near car crosses its bearing.
            candidates[far_id] = far
            continue
        occluded = False
        for near_id, near in raw_candidates.items():
            if near_id == far_id:
                continue
            if (near[0] + occlusion_gap_m < far[0] and
                    abs(near[3] - far[3]) <= occlusion_angle):
                occluded = True
                break
        if not occluded:
            candidates[far_id] = far

    # The closest visible car is always the preferred target. Do not retain
    # an old lock or favor a centered car over a nearer one: in a pack the
    # driver needs the nearest hazard, not the most stable-looking reading.
    # The confirmation filter below still rejects one-frame detections.
    desired_id = None
    if candidates:
        desired_id = min(candidates,
                         key=lambda car_id: candidates[car_id][0])

    # Confirmation: a new lock must persist for N ticks. One-frame
    # detections cannot steal the display.
    required_ticks = max(1, int(float(cfg["target_confirm_ticks"])))
    confirmed_id = None
    if desired_id is None:
        pending_target_id = None
        pending_target_count = 0
    elif locked_target_id is None:
        confirmed_id = desired_id
        pending_target_id = None
        pending_target_count = 0
    elif desired_id == locked_target_id:
        confirmed_id = locked_target_id
        pending_target_id = None
        pending_target_count = 0
    else:
        if desired_id == pending_target_id:
            pending_target_count += 1
        else:
            pending_target_id = desired_id
            pending_target_count = 1
        if pending_target_count >= required_ticks:
            confirmed_id = desired_id
            pending_target_id = None
            pending_target_count = 0
        elif locked_target_id in candidates:
            confirmed_id = locked_target_id

    locked_target_id = confirmed_id

    if confirmed_id is None:
        return None, None, speed_ms
    chosen = candidates[confirmed_id]
    return display_distance_m(chosen[0]), chosen[1], speed_ms


volts_state = 12.0    # smoothed simulated voltage
volts_moving = False  # speed-based state


def simulated_volts(vs_mph):
    """
    Speed-linked voltage display: parked sits near a resting level, moving
    sits near a charging level. Two slow sine components make the in-band
    float look organic, and the level moves at most 0.05 V per tick so
    transitions glide instead of jumping.
    """
    global volts_state, volts_moving
    if not volts_moving and vs_mph >= 3:
        volts_moving = True
    elif volts_moving and vs_mph <= 1:
        volts_moving = False

    if volts_moving:
        center, amp = 14.0, 0.1
    else:
        center, amp = 12.0, 0.2
    target = (center
              + amp * 0.7 * math.sin(sim_time * 0.35)
              + amp * 0.3 * math.sin(sim_time * 1.13 + 1.7))
    step = 0.05
    delta = target - volts_state
    if delta > step:
        delta = step
    elif delta < -step:
        delta = -step
    volts_state += delta
    return int(volts_state * 10 + 0.5)


def filtered_relative_mph(raw_mph):
    """Closing-speed filter with a per-tick rate limit."""
    global smooth_fvrs_mph
    if smooth_fvrs_mph is None:
        smooth_fvrs_mph = raw_mph
        return int(round(smooth_fvrs_mph))
    alpha = 1.0 - float(cfg["rel_smoothing"])
    desired = smooth_fvrs_mph + alpha * (raw_mph - smooth_fvrs_mph)
    max_step = float(cfg["rel_max_step_mph"])
    delta = desired - smooth_fvrs_mph
    if delta > max_step:
        delta = max_step
    elif delta < -max_step:
        delta = -max_step
    smooth_fvrs_mph += delta
    return int(round(smooth_fvrs_mph))


def reset_relative_filter():
    global smooth_fvrs_mph
    smooth_fvrs_mph = None


def update_radar(deltaT):
    """Scan for a target and refresh the displayed values."""
    global smooth_dist_m, no_target_since, demo_phase, use_rel_speed
    global cur_fvd, cur_fvrs, cur_vs, cur_volts10, cur_has_target
    global last_target_seen

    dist_m, closing_ms, speed_ms = get_radar_target()
    vs_mph = int(round(speed_ms * MPH_PER_MS))
    min_fvd_yd = int(round(float(cfg["min_range_yd"])))
    has_target = False
    demo = False

    if dist_m is not None:
        no_target_since = None
        alpha = 1.0 - float(cfg["smoothing"])
        if smooth_dist_m is None:
            smooth_dist_m = dist_m
        else:
            # Sudden gap changes need fast response, not filter lag.
            distance_jump = abs(dist_m - smooth_dist_m)
            if dist_m < 10.0 or distance_jump > 10.0:
                alpha = max(alpha, 0.90)
            smooth_dist_m += alpha * (dist_m - smooth_dist_m)
        fvd_yd = int(round(smooth_dist_m * YD_PER_M))
        raw_fvrs_mph = -closing_ms * MPH_PER_MS  # negative = closing
        # Crash/spin physics can produce absurd raw closing speeds; cap the
        # measurement to a believable band before it reaches the filter.
        rel_cap = float(cfg["rel_clamp_mph"])
        raw_fvrs_mph = max(-rel_cap, min(rel_cap, raw_fvrs_mph))
        fvrs_mph = filtered_relative_mph(raw_fvrs_mph)
        has_target = True
        last_target_seen = sim_time
    else:
        smooth_dist_m = None
        reset_relative_filter()
        if sim_time - last_target_seen < TARGET_COAST_S:
            # Target-loss coast: at the detection-cone edge the lock can
            # bounce for a tick or two. Hold the last reading briefly so
            # the idle weave doesn't flash in (found via the hardware rig).
            fvd_yd, fvrs_mph = cur_fvd, cur_fvrs
            has_target = True
        else:
            if speed_ms >= 0.5:
                no_target_since = None
            elif demo_enabled:
                if no_target_since is None:
                    no_target_since = sim_time
                if sim_time - no_target_since >= float(cfg["demo_idle_s"]):
                    demo = True
                    demo_phase += deltaT * 0.15
                    dist_yd = 80.0 + 50.0 * math.sin(demo_phase)           # 30-130 yd
                    d_rate = 50.0 * 0.15 * math.cos(demo_phase)            # yd/s
                    closing_mph = -d_rate * (3600.0 / 1760.0)
                    fvd_yd = max(min_fvd_yd, int(round(dist_yd)))
                    fvrs_mph = max(-99, min(99, int(round(-closing_mph))))
                    has_target = True
            if not demo:
                fvd_yd = 278
                fvrs_mph = 0

    fvrs_mph = max(-99, min(99, fvrs_mph))
    fvd_yd = max(min_fvd_yd, min(278, fvd_yd))
    volts10 = simulated_volts(vs_mph)

    # Auto screen: distance at low speed, closing speed once rolling.
    if has_target:
        if not use_rel_speed and vs_mph >= 11:
            use_rel_speed = True
        elif use_rel_speed and vs_mph <= 9:
            use_rel_speed = False
    else:
        use_rel_speed = False

    cur_fvd, cur_fvrs, cur_vs = fvd_yd, fvrs_mph, vs_mph
    cur_volts10 = volts10
    cur_has_target = has_target
    return fvd_yd, fvrs_mph, vs_mph, has_target, demo


# ============================================================
# AC APP LIFECYCLE
# ============================================================
def acMain(ac_version):
    global use_textures, tex_h, tex_v, tex_dot, tex_splash
    global app_window, lbl_title, lbl_target
    global indicator_until, splash_until, last_state_mtime
    load_state()
    last_state_mtime = _state_mtime()
    try:
        app = ac.newApp(APP_NAME)
        app_window = app
        try:
            ac.setTitle(app, "")
        except Exception:
            pass
        try:
            ac.drawBorder(app, 0)
        except Exception as e:
            ac.console("RDAS Sim: window setup failed: {0}".format(e))

        # --- display textures ---
        try:
            ac.setBackgroundTexture(app, TEX_PREFIX + "bg.png")
            tex_h = ac.newTexture(TEX_PREFIX + "seg_h.png")
            tex_v = ac.newTexture(TEX_PREFIX + "seg_v.png")
            tex_dot = ac.newTexture(TEX_PREFIX + "dot.png")
            try:
                tex_splash = ac.newTexture(TEX_PREFIX + "splash.png")
            except Exception:
                tex_splash = None  # splash is optional; display still works
            use_textures = True
        except Exception as e:
            use_textures = False
            ac.console("RDAS Sim: textures failed ({0}) — using text".format(e))

        apply_layout()  # sizes the window

        # --- GL render callback (required: gl* calls do nothing in acUpdate) ---
        try:
            ac.addRenderCallback(app, onRender)
        except Exception as e:
            ac.console("RDAS Sim: render callback failed: {0}".format(e))

        # --- text fallback UI (only used if textures failed) ---
        if not use_textures:
            try:
                lbl_title = ac.addLabel(app, "RDAS SIM")
                ac.setPosition(lbl_title, 10, 4)
                lbl_target = ac.addLabel(app, "TARGET: scanning")
                ac.setPosition(lbl_target, 10, 28)
            except Exception:
                pass
    except Exception as e:
        ac.console("RDAS Sim: init failed: {0}".format(e))

    splash_until = sim_time + SPLASH_SECONDS
    indicator_until = splash_until + 1.0  # greeting flash right after splash
    return APP_NAME


def _set_text(lbl, text):
    if lbl is None:
        return
    try:
        ac.setText(lbl, text)
    except Exception:
        pass


def onRender(deltaT):
    """AC render callback — gl* calls only draw from here, never acUpdate."""
    if not use_textures:
        return
    try:
        draw_display()
    except Exception:
        pass


def acUpdate(deltaT):
    global time_since_tick, sim_time
    sim_time += deltaT
    time_since_tick += deltaT

    if time_since_tick < tick_interval:
        return
    dt = time_since_tick
    time_since_tick = 0.0

    # Settings app writes the shared state file; pick up changes live.
    try:
        poll_state()
    except Exception:
        pass

    try:
        fvd, fvrs, vs, has_target, demo = update_radar(dt)
    except Exception as e:
        ac.console("RDAS Sim error: {0}".format(e))
        return

    send_display_udp(demo)  # v1.2: mirror the display to localhost UDP

    # text fallback status (no-op when textures are active)
    if has_target:
        tag = " (demo)" if demo else ""
        _set_text(lbl_target, "TARGET d={0} yd  rel={1:+d} mph{2}".format(fvd, fvrs, tag))
    else:
        _set_text(lbl_target, "TARGET: none ahead (v={0} mph)".format(vs))


def acShutdown():
    global udp_socket, relay_file
    save_state()
    try:
        if udp_socket is not None:
            udp_socket.close()
    except Exception:
        pass
    udp_socket = None
    try:
        if relay_file is not None:
            relay_file.close()
    except Exception:
        pass
    relay_file = None
    ac.console("RDAS Sim: shutdown")
