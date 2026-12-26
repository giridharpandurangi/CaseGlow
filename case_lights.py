"""
CaseGlow's lights, for the NZXT H710i (Smart Device V1; V2 is untested).

  Video or game on screen    ->  lights follow the colours on the screen
  Music or other sound       ->  lights move with the beat
  Nothing playing            ->  slow, dim colour drift

Setup (once):   py -m pip install hidapi numpy dxcam soundcard mss
Check lights:   py case_lights.py --test
Run:            py case_lights.py            (Ctrl+C to stop)

Quit NZXT CAM from the system tray first, or the two will fight over the lights.
This script sends lighting commands only. It never changes fan speeds.
"""

import argparse
import colorsys
import ctypes
import os
import sys
import threading
import time
import tomllib

try:
    import numpy as np
except ImportError:
    sys.exit("Missing packages. Run:  py -m pip install hidapi numpy dxcam soundcard mss")

# ---------------------------------------------------------------- settings ---
# These are the defaults. settings.toml, next to this file, overrides them while running.
BRIGHTNESS = 1.0       # 0.0 to 1.0, for everything
IDLE_BRIGHTNESS = 0.35 # when nothing is playing
COLOUR_BOOST = 1.4     # 1.0 = as on screen, higher = more vivid
SOUND_KICK = 0.35      # how much bass pulses the lights in movies/games, 0 = off
RISE, FALL = 0.55, 0.22  # how fast lights brighten / fade, 0 to 1
FPS = 25
VIDEO_TITLES = ("youtube", "netflix", "hotstar")   # windows with these titles count as video when not full screen
NOT_VIDEO = ("youtube music",)          # ...except these, which move with the beat
PLAYERS = ("chrome.exe", "msedge.exe", "firefox.exe", "vlc.exe", "applicationframehost.exe")
                       # full-screen programs that show video; anything else counts as a game
GAME_BOOST = 1.2       # COLOUR_BOOST for games
ZONES = 8              # the screen is split into this many vertical slices

SETTINGS_FILE = os.path.join(os.path.dirname(os.path.abspath(__file__)), "settings.toml")
LIMITS = {"brightness": (0, 2), "colour_strength": (0, 3), "speed": (0.1, 5), "pulse": (0, 1),
          "look_from": (0, 0.9), "look_to": (0.1, 1), "effects": (0, 3)}


class Settings:
    """Reads settings.toml again whenever it is saved. A mistake in it keeps the last good values."""
    def __init__(self, path=SETTINGS_FILE):
        self.path, self.stamp, self.data, self.next = path, None, {}, 0.0

    def refresh(self):
        if time.time() < self.next:
            return
        self.next = time.time() + 0.5
        try:
            stamp = os.stat(self.path).st_mtime_ns
            if stamp == self.stamp:
                return
            self.stamp = stamp
            with open(self.path, encoding="utf-8-sig") as f:
                data = tomllib.loads(f.read())
        except FileNotFoundError:
            return
        except (OSError, ValueError) as e:
            print(f"settings.toml has a mistake, keeping the last good settings: {e}", flush=True)
            return
        first, self.data = not self.data, data
        if not first:
            print("Settings updated", flush=True)

    def _section(self, *names):
        part = self.data
        for n in names:
            part = part.get(n) if isinstance(part, dict) else None
        out = {}
        for k, v in (part.items() if isinstance(part, dict) else ()):
            if k in LIMITS and isinstance(v, (int, float)) and not isinstance(v, bool):
                out[k] = min(max(float(v), LIMITS[k][0]), LIMITS[k][1])
        return out

    def named_games(self):
        games = self.data.get("game")
        return {k.lower(): k for k in games} if isinstance(games, dict) else {}

    def get(self, kind, app=""):
        """The values for "video", "games", "music" or "idle"; a game's own section wins."""
        out = {"brightness": {"idle": IDLE_BRIGHTNESS, "white": 0.7}.get(kind, BRIGHTNESS), "speed": 1.0, "pulse": 0.8 if kind == "wiz" else SOUND_KICK,
               "colour_strength": GAME_BOOST if kind == "games" else COLOUR_BOOST,
               "look_from": 0.0, "look_to": 1.0, "effects": 1.0 if kind == "games" else 0.0}
        out.update(self._section(kind))
        if kind == "games":
            name = self.named_games().get(app.lower())
            out.update(self._section("game", name) if name else {})
        return out

    def white(self):
        """True while everything should be plain white light, with no effects."""
        part = self.data.get("white")
        return isinstance(part, dict) and part.get("on") is True

    def wiz(self):
        """WiZ bulbs: whether to use them, whether they also follow music, and how bright."""
        part = self.data.get("wiz")
        part = part if isinstance(part, dict) else {}
        return {"on": part.get("on") is True, "music": part.get("music") is True,
                "brightness": self.get("wiz")["brightness"], "pulse": self.get("wiz")["pulse"]}

    def video_titles(self):
        v = self.data.get("video_windows")
        good = [x.lower() for x in v if isinstance(x, str) and x.strip()] if isinstance(v, list) else None
        return tuple(good) if good is not None else VIDEO_TITLES


SETTINGS = Settings()

# ---------------------------------------------------------------- the case ---
NZXT = 0x1E71
SMART_V1 = 0x1714      # older controller with its own light protocol, one channel
CONTROLLERS = {        # USB product id -> name; all but SMART_V1 share one light protocol
    SMART_V1: "Smart Device V1",
    0x2006: "Smart Device V2", 0x200D: "Smart Device V2", 0x200F: "Smart Device V2",
    0x2001: "HUE 2", 0x2002: "HUE 2 Ambient",
    0x2009: "RGB & Fan Controller", 0x200E: "RGB & Fan Controller", 0x2010: "RGB & Fan Controller",
}
LEDS_IN = {            # accessory id reported by the controller -> number of LEDs
    0x01: 10, 0x02: 8, 0x04: 10, 0x05: 8, 0x06: 6, 0x08: 14, 0x09: 15, 0x0A: 10,
    0x0B: 8, 0x0C: 8, 0x10: 8, 0x11: 1, 0x13: 18, 0x14: 18, 0x15: 20, 0x16: 20,
    0x17: 8, 0x18: 8, 0x19: 8, 0x1C: 16, 0x1D: 24,
}
MAX_LEDS = 40          # per channel


class CaseLights:
    def __init__(self):
        self.dev = None
        self.channels = []       # list of (channel number, LED count)
        self.name = ""
        self.v1 = False

    def connect(self):
        try:
            import hid
        except ImportError:
            sys.exit("Missing packages. Run:  py -m pip install hidapi numpy dxcam soundcard mss")
        found = hid.enumerate(NZXT, 0)
        for info in found:
            if info["product_id"] not in CONTROLLERS:
                continue
            dev = hid.device()
            try:
                dev.open_path(info["path"])
            except OSError:
                continue
            self.dev, self.name = dev, CONTROLLERS[info["product_id"]]
            self.v1 = info["product_id"] == SMART_V1
            self.channels = self._find_leds_v1() if self.v1 else self._find_leds()
            return True
        self.found = sorted({f"{i['product_id']:04x} {i.get('product_string') or ''}".strip()
                             for i in found})
        return False

    def close(self):
        """Switch the lights off and let go of the controller."""
        try:
            self.show(np.zeros((ZONES, 3)))
            self.dev.close()
        except (OSError, ValueError, AttributeError):
            pass
        self.dev = None

    def _send(self, data, size=64):
        if self.dev.write(bytes(data) + bytes(size - len(data))) < 0:
            raise OSError("the case stopped answering")

    def _find_leds(self):
        """Ask the controller which strips and fans are plugged in."""
        self._send([0x20, 0x03])
        end = time.time() + 1.5
        while time.time() < end:
            msg = self.dev.read(64, 200)
            if msg and msg[0] == 0x21 and msg[1] == 0x03:
                out = []
                for ch in range(min(msg[14], 8)):
                    parts = msg[15 + 6 * ch: 21 + 6 * ch]
                    leds = min(sum(LEDS_IN.get(p, 8) for p in parts if p), MAX_LEDS)
                    if leds:
                        out.append((ch, leds))
                if out:
                    return out
                break
        return [(0, MAX_LEDS), (1, MAX_LEDS)]   # no answer: light everything

    def _find_leds_v1(self):
        """V1 repeats its status by itself, so this only listens and sends nothing."""
        end = time.time() + 2
        while time.time() < end:
            msg = self.dev.read(64, 500)
            if len(msg) >= 18 and msg[0] == 0x04:
                size = 10 if msg[16] >> 3 == 0 else 8     # HUE+ strip or Aer RGB fan
                if msg[17]:
                    return [(0, min(msg[17] * size, MAX_LEDS))]
                break
        print("The controller did not report any LEDs; trying all 40.")
        return [(0, MAX_LEDS)]

    def _show_v1(self, grb):
        # liquidctl puts 19 LEDs in the first packet, OpenRGB 20. Sending LED 20 in both
        # places is right either way for this case's 20 LEDs. Check again if LEDs are added.
        self._send(bytes([0x02, 0x4B, 0, 0, 0]) + grb[:60], 65)
        self._send(bytes([0x03]) + grb[57:], 65)

    def show(self, rgb):
        """rgb: array of (zones, 3), 0..1. Stretched across the LEDs of each channel."""
        rgb = np.clip(rgb, 0, 1)
        for ch, count in self.channels:
            at = np.linspace(0, len(rgb) - 1, count)
            leds = np.stack([np.interp(at, range(len(rgb)), rgb[:, c]) for c in range(3)], 1)
            leds = (leds ** 2.2 * 255 + 0.5).astype(np.uint8)
            grb = leds[:, [1, 0, 2]].tobytes()          # the controller wants green first
            if self.v1:
                self._show_v1(grb)
                continue
            bit = 1 << ch
            self._send(bytes([0x22, 0x10, bit, 0x00]) + grb[:60])
            if count > 20:
                self._send(bytes([0x22, 0x11, bit, 0x00]) + grb[60:120])
            self._send([0x22, 0xA0, bit, 0, 0x01, 0, 0, 0x28, 0, 0, 0x80, 0, 0x32, 0, 0, 0x01])


class PretendLights:
    """--simulate: draws the lights in the terminal instead."""
    name, channels = "simulated", [(0, 40)]

    def connect(self):
        os.system("")            # turns on colour in the Windows console
        return True

    def show(self, rgb):
        line = "".join("\x1b[48;2;%d;%d;%dm     " % tuple(int(v * 255) for v in c)
                       for c in np.clip(rgb, 0, 1))
        print("\r" + line + "\x1b[0m", end="", flush=True)


# -------------------------------------------------------------- the screen ---
class Screen:
    def __init__(self, monitor=None):
        self.monitor, self.cam, self.sct, self.retry_at = monitor, None, None, 0
        self._open()

    def _open(self):
        if sys.platform == "win32":
            try:
                import dxcam
                self.cam = dxcam.create(output_idx=self.monitor, output_color="BGRA",
                                        processor_backend="numpy")
                if self.cam is not None:
                    return
            except Exception as e:
                print(f"Fast screen capture is not available ({e}); using the slower one.")
        import mss
        self.sct = (getattr(mss, "MSS", None) or mss.mss)()

    def pixels(self):
        """A small RGB copy of the screen (0..1), or None if nothing changed."""
        if self.cam is not None:
            try:
                frame = self.cam.grab(copy=False)
            except Exception:
                # Happens briefly when a game switches in or out of full screen.
                if time.time() > self.retry_at:
                    self.retry_at = time.time() + 2
                    try:
                        self.cam.release()
                    except Exception:
                        pass
                    self.cam = None
                    self._open()
                return None
            if frame is None:
                return None
        else:
            shot = self.sct.grab(self.sct.monitors[(self.monitor or 0) + 1])
            frame = np.frombuffer(shot.bgra, np.uint8).reshape(shot.height, shot.width, 4)
        h, w = frame.shape[:2]
        small = frame[::max(1, h // 54), ::max(1, w // 96), 2::-1]
        return small.astype(np.float32) / 255


def screen_colours(px, boost=COLOUR_BOOST):
    """Turn screen pixels into one strong colour per vertical slice."""
    rows = np.flatnonzero(px.max(axis=(1, 2)) > 0.06)
    if len(rows) == 0:
        return np.zeros((ZONES, 3))
    px = px[rows[0]: rows[-1] + 1]                    # cut the black bars off movies
    out = np.zeros((ZONES, 3))
    for i, part in enumerate(np.array_split(px, ZONES, axis=1)):
        p = part.reshape(-1, 3)
        high, low = p.max(1), p.min(1)
        weight = 0.03 + (high - low) * high           # vivid pixels count more than grey
        colour = (p * weight[:, None]).sum(0) / weight.sum()
        if colour.max() < 0.01:
            continue
        colour = colour / colour.max()
        colour = np.clip(1 - (1 - colour) * boost, 0, 1)
        out[i] = colour * min(1.0, 1.2 * float(high.mean()) ** 0.7)
    return out


def game_colours(px, boost=GAME_BOOST, top=0.0, bottom=1.0):
    """Like screen_colours, but follows the colour that covers most of each slice, so small
    bright icons and health bars do not take over."""
    if bottom - top >= 0.1:
        px = px[int(top * len(px)):int(np.ceil(bottom * len(px)))]
    out = np.zeros((ZONES, 3))
    for i, part in enumerate(np.array_split(px, ZONES, axis=1)):
        p = part.reshape(-1, 3)
        high, low = p.max(1), p.min(1)
        spread = high - low
        safe = np.where(spread > 0, spread, 1)
        r, g, b = p.T
        hue = np.where(high == r, (g - b) / safe % 6,
                       np.where(high == g, (b - r) / safe + 2, (r - g) / safe + 4))
        group = np.where(spread < 0.12 * high + 0.01, 24, (hue * 4 + 0.5).astype(int) % 24)   # 24 = grey
        weight = 0.05 * (high > 0.03) + np.minimum(high, 0.35)
        amount = np.bincount(group, weight, 25)
        if amount.sum() < 1e-6:
            continue
        near = amount.copy()                          # neighbouring hues support each other
        near[:24] += 0.5 * (np.roll(amount[:24], 1) + np.roll(amount[:24], -1))
        share = near ** 2 * (amount > 0)
        mean = np.stack([np.bincount(group, weight * p[:, c], 25) for c in range(3)], 1)
        mean /= np.maximum(amount, 1e-9)[:, None]
        colour = (mean * share[:, None]).sum(0) / share.sum()
        if colour.max() < 0.01:
            continue
        colour = np.clip(1 - (1 - colour / colour.max()) * boost, 0, 1)
        out[i] = colour * min(1.0, 1.2 * float(high.mean()) ** 0.7)
    return out


def blocks3(x, how):
    """Combine every block with its 8 neighbours, using np.add or np.maximum."""
    x = np.pad(x, ((1, 1), (1, 1), (0, 0)), mode="edge")
    x = how(how(x[:-2], x[1:-1]), x[2:])
    return how(how(x[:, :-2], x[:, 1:-1]), x[:, 2:])


class Effects:
    """Flashes the lights when something bright suddenly appears, such as a spell, and spreads
    it along the strips. Bright things that were already there, or only drift, do not count."""
    def __init__(self):
        self.usual, self.usual_glow, self.at = None, 0.0, 0.0
        self.power, self.colour = np.zeros(ZONES), np.zeros((ZONES, 3))

    def add(self, px, colours, strength, boost, top, bottom):
        if bottom - top >= 0.1:
            px = px[int(top * len(px)):int(np.ceil(bottom * len(px)))]
        px = blocks3(px, np.add) / 9                  # single sparkling dots do not count
        high = px.max(2)
        bright = np.where(high > 0.4, high * (0.3 + high - px.min(2)), 0)
        glow = float(bright.mean())
        now = time.time()
        gap, self.at = now - self.at, now
        if self.usual is None or self.usual.shape != px.shape or gap > 1:
            self.usual, self.usual_glow, self.power = px.copy(), glow, np.zeros(ZONES)
            return colours
        rise = (px - blocks3(self.usual, np.maximum)).max(2)
        new = (rise > 0.15) & (bright > 0)
        weight = np.where(new, bright, 0)
        # Walking swaps bright things for others; a spell adds light to the whole picture.
        extra = np.clip((glow - 1.03 * self.usual_glow) / max(float(weight.mean()), 1e-6), 0, 1)
        self.usual += (px - self.usual) * min(1, gap * 0.8)
        self.usual_glow += (glow - self.usual_glow) * min(1, gap * 0.8)
        self.power = self.power * np.exp(-gap / 0.3)
        if new.mean() > 0.5:                          # a new scene, not a spell
            self.usual, self.usual_glow = px.copy(), glow
        elif extra > 0:
            for i, (w, part) in enumerate(zip(np.array_split(weight, ZONES, 1), np.array_split(px, ZONES, 1))):
                power = min(1.0, 60 * strength * extra * w.mean())
                if power > 0.1 and power >= self.power[i]:
                    c = (part * w[:, :, None]).sum((0, 1)) / w.sum()
                    self.power[i] = power
                    self.colour[i] = np.clip(1 - (1 - c / c.max()) * boost, 0, 1)
        if self.power.max() < 0.02:
            return colours
        zone = np.arange(ZONES)
        reach = self.power * 0.8 ** np.abs(zone[:, None] - zone)
        mix, share = reach.max(1, keepdims=True), reach ** 2
        flash = share @ self.colour / np.maximum(share.sum(1, keepdims=True), 1e-9)
        return colours * (1 - mix) + flash * mix


def save_snapshot(px, colours, number):
    """For --details: the small picture the program saw, with the lights' colours under it."""
    import mss.tools
    bar = np.repeat(np.clip(colours, 0, 1), 12, axis=0)[None, :px.shape[1]]
    img = np.concatenate([px, np.repeat(bar, 10, axis=0)]) if bar.shape[1] == px.shape[1] else px
    img = (img.repeat(4, 0).repeat(4, 1) * 255).astype(np.uint8)
    os.makedirs("snapshots", exist_ok=True)
    mss.tools.to_png(img.tobytes(), (img.shape[1], img.shape[0]), output=f"snapshots/{number:02d}.png")


# --------------------------------------------------------------- the sound ---
class Sound(threading.Thread):
    """Listens to what the PC is playing (not the microphone)."""
    RATE, BLOCK = 48000, 1024

    def __init__(self):
        super().__init__(daemon=True)
        self.bands = np.zeros(3)       # bass, middle, treble: 0..1
        self.beats = 0
        self.last_heard = 0.0
        self._peak = np.full(3, 1e-3)
        self._avg = 0.0
        self._last_beat = 0.0

    @property
    def playing(self):
        return time.time() - self.last_heard < 2.0

    def run(self):
        try:
            import soundcard as sc     # must be loaded inside this thread on Windows
            import warnings            # a skipped bit of sound does not matter here
            warnings.filterwarnings("ignore", message="data discontinuity")
        except Exception as e:
            print(f"Sound sync is off ({e}).")
            return
        while True:
            try:
                speaker = sc.default_speaker()
                mic = sc.get_microphone(speaker.id, include_loopback=True)
                with mic.recorder(samplerate=self.RATE, blocksize=self.BLOCK) as rec:
                    check = time.time() + 3
                    while True:
                        self.hear(rec.record(numframes=self.BLOCK).mean(axis=1))
                        if time.time() > check:      # follow a switch to headphones etc.
                            check = time.time() + 3
                            if sc.default_speaker().id != speaker.id:
                                break
            except Exception:
                self.bands = np.zeros(3)
                time.sleep(2)

    def hear(self, wave):
        if np.sqrt((wave ** 2).mean()) > 5e-4:
            self.last_heard = time.time()
        power = np.abs(np.fft.rfft(wave * np.hanning(len(wave)))) / len(wave)
        hz = np.fft.rfftfreq(len(wave), 1 / self.RATE)
        now = np.array([power[(hz >= a) & (hz < b)].max()
                        for a, b in ((30, 160), (160, 2000), (2000, 10000))])
        self._peak = np.maximum(np.maximum(self._peak * 0.9985, now), 1e-3)
        level = now / self._peak                      # adjusts itself to the volume
        self.bands = np.maximum(level, self.bands * 0.82)
        if level[0] > 0.45 and level[0] > 1.5 * self._avg and time.time() - self._last_beat > 0.18:
            self.beats += 1
            self._last_beat = time.time()
        self._avg = self._avg * 0.95 + level[0] * 0.05


def music_colours(sound, t):
    """Bass fills the middle, treble sparkles at the ends, each beat shifts the colour."""
    bass, mid, treble = sound.bands
    out = np.zeros((ZONES, 3))
    for i in range(ZONES):
        edge = abs(i - (ZONES - 1) / 2) / ((ZONES - 1) / 2)
        value = 0.12 + 0.88 * max(bass * (1 - 0.6 * edge), 0.5 * mid, treble * edge * 0.9)
        out[i] = colorsys.hsv_to_rgb((t * 0.02 + sound.beats * 0.13 + edge * 0.12) % 1, 1.0, value)
    return out


def idle_colours(t, brightness=IDLE_BRIGHTNESS):
    return np.array([colorsys.hsv_to_rgb((t * 0.01 + i * 0.03) % 1, 0.9, min(brightness, 1))
                     for i in range(ZONES)])


# -------------------------------------------------- is a movie or game up? ---
def full_screen_app():
    """Name of the full-screen program in front, or '' if there is none."""
    if sys.platform != "win32":
        return ""
    from ctypes import wintypes as w
    u, k = ctypes.WinDLL("user32"), ctypes.WinDLL("kernel32")
    u.GetForegroundWindow.restype = w.HWND
    u.MonitorFromWindow.restype = w.HMONITOR
    u.MonitorFromWindow.argtypes = [w.HWND, w.DWORD]
    u.GetWindowRect.argtypes = [w.HWND, ctypes.POINTER(w.RECT)]
    u.GetClassNameW.argtypes = [w.HWND, w.LPWSTR, ctypes.c_int]
    u.GetWindowThreadProcessId.argtypes = [w.HWND, ctypes.POINTER(w.DWORD)]
    k.OpenProcess.restype = w.HANDLE
    k.OpenProcess.argtypes = [w.DWORD, w.BOOL, w.DWORD]
    k.CloseHandle.argtypes = [w.HANDLE]
    k.QueryFullProcessImageNameW.argtypes = [w.HANDLE, w.DWORD, w.LPWSTR, ctypes.POINTER(w.DWORD)]

    class MONITORINFO(ctypes.Structure):
        _fields_ = [("cbSize", w.DWORD), ("rcMonitor", w.RECT), ("rcWork", w.RECT), ("dwFlags", w.DWORD)]
    u.GetMonitorInfoW.argtypes = [w.HMONITOR, ctypes.POINTER(MONITORINFO)]

    win = u.GetForegroundWindow()
    if not win:
        return ""
    cls = ctypes.create_unicode_buffer(64)
    u.GetClassNameW(win, cls, 64)
    if cls.value in ("Progman", "WorkerW", "Shell_TrayWnd", "XamlExplorerHostIslandWindow"):
        return ""                                     # the desktop itself, taskbar, Alt+Tab
    r, mi = w.RECT(), MONITORINFO(cbSize=ctypes.sizeof(MONITORINFO))
    u.GetWindowRect(win, ctypes.byref(r))
    u.GetMonitorInfoW(u.MonitorFromWindow(win, 2), ctypes.byref(mi))
    m = mi.rcMonitor
    if not (r.left <= m.left and r.top <= m.top and r.right >= m.right and r.bottom >= m.bottom):
        return ""
    pid = w.DWORD()
    u.GetWindowThreadProcessId(win, ctypes.byref(pid))
    proc, name = k.OpenProcess(0x1000, False, pid.value), "full-screen app"
    if proc:
        buf, size = ctypes.create_unicode_buffer(512), w.DWORD(512)
        if k.QueryFullProcessImageNameW(proc, 0, buf, ctypes.byref(size)):
            name = os.path.basename(buf.value)
        k.CloseHandle(proc)
    return "" if name.lower() in ("lockapp.exe", "logonui.exe") else name    # not the lock screen


# ------------------------------------------------------ a video in a window ---
def video_window():
    """(left, top, right, bottom) of a visible YouTube/Netflix window as 0..1 of the main
    screen, or None. It need not be the active window, but most of it must be uncovered."""
    if sys.platform != "win32":
        return None
    from ctypes import wintypes as w
    u, dwm = ctypes.WinDLL("user32"), ctypes.WinDLL("dwmapi")
    u.GetWindowTextW.argtypes = [w.HWND, w.LPWSTR, ctypes.c_int]
    u.GetWindowRect.argtypes = [w.HWND, ctypes.POINTER(w.RECT)]
    u.IsWindowVisible.argtypes = u.IsIconic.argtypes = [w.HWND]
    u.WindowFromPoint.argtypes, u.WindowFromPoint.restype = [w.POINT], w.HWND
    u.GetAncestor.argtypes, u.GetAncestor.restype = [w.HWND, w.UINT], w.HWND
    dwm.DwmGetWindowAttribute.argtypes = [w.HWND, w.DWORD, ctypes.c_void_p, w.DWORD]
    sw, sh = u.GetSystemMetrics(0), u.GetSystemMetrics(1)
    found = []

    @ctypes.WINFUNCTYPE(w.BOOL, w.HWND, w.LPARAM)
    def look(win, _):
        if not u.IsWindowVisible(win) or u.IsIconic(win):
            return True
        title = ctypes.create_unicode_buffer(512)
        u.GetWindowTextW(win, title, 512)
        name = title.value.lower()
        if not any(v in name for v in SETTINGS.video_titles()) or any(v in name for v in NOT_VIDEO):
            return True
        hidden = w.DWORD()                            # e.g. on another virtual desktop
        dwm.DwmGetWindowAttribute(win, 14, ctypes.byref(hidden), 4)
        r = w.RECT()
        u.GetWindowRect(win, ctypes.byref(r))
        l, t, rt, b = max(r.left, 0), max(r.top, 0), min(r.right, sw), min(r.bottom, sh)
        if hidden.value or rt - l < 200 or b - t < 150:
            return True
        spots = [(l + (rt - l) * (i + 0.5) / 5, t + (b - t) * (j + 0.5) / 5)
                 for i in range(5) for j in range(5)]
        seen = sum(u.GetAncestor(u.WindowFromPoint(w.POINT(int(x), int(y))), 2) == win for x, y in spots)
        if seen < 15:
            return True
        found.append((l / sw, t / sh, rt / sw, b / sh))
        return False                                  # windows come front to back: take the first

    u.EnumWindows(look, 0)
    return found[0] if found else None


def picture_hidden(px, window=None):
    """True if the picture is blacked out (copy protection), even with subtitles on top.
    Real dark scenes are nearly black, not exactly black, so they do not count."""
    if window:                                        # skip the browser's tabs and address bar
        h, w = px.shape[:2]
        top = window[1] + 0.15 * (window[3] - window[1])
        px = px[int(top * h):int(window[3] * h), int(window[0] * w):int(window[2] * w)]
    return px.size > 0 and float((px.max(axis=2) <= 0.01).mean()) > 0.93


def site_in_front():
    """Which of VIDEO_TITLES the active window's title contains, for the --details log."""
    if sys.platform != "win32":
        return ""
    u = ctypes.WinDLL("user32")
    u.GetForegroundWindow.restype = ctypes.c_void_p
    u.GetWindowTextW.argtypes = [ctypes.c_void_p, ctypes.c_wchar_p, ctypes.c_int]
    title = ctypes.create_unicode_buffer(512)
    u.GetWindowTextW(u.GetForegroundWindow(), title, 512)
    return next((v for v in SETTINGS.video_titles() if v in title.value.lower()), "other")


class VideoArea:
    """Finds the moving picture inside a window, so the page around it is ignored."""
    def __init__(self):
        self.rect, self.last, self.often, self.moved_at = None, None, None, 0.0

    @property
    def active(self):
        return time.time() - self.moved_at < 6

    def crop(self, px, rect):
        """The video part of px, or None while nothing that looks like a video is moving."""
        h, w = px.shape[:2]
        part = px[int(rect[1] * h):int(np.ceil(rect[3] * h)), int(rect[0] * w):int(np.ceil(rect[2] * w))]
        if rect != self.rect or self.last is None or self.last.shape != part.shape:
            self.rect, self.last, self.often = rect, part.copy(), np.zeros(part.shape[:2])
            self.moved_at = 0.0
            return None
        moving = np.abs(part - self.last).max(axis=2) > 0.02
        self.last = part.copy()
        self.often += (moving - self.often) * 0.01    # scrolling fades out, a video keeps going
        top = self.often.max()
        if top < 0.05:
            return None
        busy = self.often > 0.25 * top
        cols, rows = busy.sum(0), busy.sum(1)
        cols, rows = np.flatnonzero(cols >= 0.3 * cols.max()), np.flatnonzero(rows >= 0.3 * rows.max())
        area = part[rows[0]:rows[-1] + 1, cols[0]:cols[-1] + 1]
        if area.shape[0] < 5 or area.shape[1] < 8:
            return None
        if moving.mean() > 0.01:
            self.moved_at = time.time()
        return area


# -------------------------------------------------------------- main loop ---
def pick_scene(mode, app, sound_on, black_for, video=False):
    """Decide what the lights should do right now."""
    if mode != "auto":
        return mode
    if app:
        # Netflix, Prime etc. hide the picture from capture. Use the sound instead.
        return "music" if black_for > 3 and sound_on else "screen"
    if video:
        return "music" if black_for > 3 and sound_on else "screen"
    return "music" if sound_on else "idle"


def light_test(lights):
    for name, colour in (("RED", (1, 0, 0)), ("GREEN", (0, 1, 0)), ("BLUE", (0, 0, 1)), ("WHITE", (1, 1, 1))):
        print(f"The case should now be {name}", flush=True)
        lights.show(np.tile(np.array(colour, float), (ZONES, 1)))
        time.sleep(4)
    count = max(n for _, n in lights.channels)
    print("Now one red LED should move along the strips, twice", flush=True)
    for i in list(range(count)) * 2:
        dot = np.zeros((count, 3))
        dot[i] = (1, 0, 0)
        lights.show(dot)
        time.sleep(0.3)
    print("Staying on: first half red, second half blue, very first LED green", flush=True)
    halves = np.zeros((count, 3))
    halves[:count // 2, 0] = 1
    halves[count // 2:, 2] = 1
    halves[0] = (0, 1, 0)
    lights.show(halves)
    print("Test finished.")


def run(lights, args, seconds=None, control=None):
    """control: set by the tray app (app.py) to pause, stop and show what is going on."""
    if control:
        screen, sound = control.screen, control.sound
    else:
        screen, sound = None, Sound()
        sound.start()
    now = np.zeros((ZONES, 3))
    target = now.copy()
    start = time.time()
    app, next_check, black_since, scene_was = "", 0.0, None, None
    window, window_at, area, next_note = None, 0.0, VideoArea(), 0.0
    shots, effects, flash_peak, flash_shot = 0, Effects(), 0.0, 0.0
    while seconds is None or time.time() - start < seconds:
        if control and control.leave():
            return
        tick = time.time()
        t = tick - start
        SETTINGS.refresh()
        if tick >= next_check:
            app, next_check = full_screen_app(), tick + 0.5
            spotted = video_window() if args.mode == "auto" and not app else None
            if spotted:
                window, window_at = spotted, tick
            elif app or tick - window_at > 3:         # ride out a menu or Alt+Tab over the video
                window = None
        black_for = tick - black_since if black_since else 0
        scene = pick_scene(args.mode, app, sound.playing, black_for,
                           window is not None and area.active)
        if args.mode == "auto" and SETTINGS.white():
            scene = "white"

        game = bool(app) and app.lower() not in PLAYERS
        if control:
            control.seen(scene, app, game)
        use = SETTINGS.get({"screen": "games" if game else "video"}.get(scene, scene), app)

        # Keep looking at the screen under a full-screen app, even in the music fallback,
        # so the lights go back to screen colours as soon as there is a picture.
        if scene == "screen" or (args.mode == "auto" and scene != "white" and (app or window)):
            screen = screen or Screen(args.monitor)
            if control:
                control.screen = screen
            px = screen.pixels()
            if px is not None:
                hidden = picture_hidden(px, window) or (not window and px.max() < 0.06)
                black_since = (black_since or tick) if hidden else None
                if window:
                    px = area.crop(px, window)
            noting = getattr(args, "details", False) and tick >= next_note
            if noting:
                next_note = tick + 3
                print(time.strftime("%H:%M:%S"), f"{app or 'window'} / front: {site_in_front()} | lights: {scene} |"
                      f" picture {'HIDDEN' if black_since else 'visible'} | sound {'on' if sound.playing else 'off'}"
                      f" | target brightness {target.max():.2f} colour {np.ptp(target, axis=1).max():.2f}"
                      f" | strongest effect {flash_peak:.2f}", flush=True)
                flash_peak = 0.0
            if px is not None:
                seen = (game_colours(px, use["colour_strength"], use["look_from"], use["look_to"]) if game
                        else screen_colours(px, use["colour_strength"]))
                if game and use["effects"] > 0:
                    seen = effects.add(px, seen, use["effects"], use["colour_strength"], use["look_from"], use["look_to"])
                    flash_peak = max(flash_peak, effects.power.max())
                    if effects.power.max() > 0.5 and tick > flash_shot + 1 and getattr(args, "details", False):
                        noting, flash_shot = True, tick       # also keep pictures of the effects
                if noting and app.lower() in SETTINGS.named_games():   # only for games listed by name
                    save_snapshot(px, seen, shots % 40)
                    shots += 1
                if args.flip:
                    seen = seen[::-1]
                if scene == "screen":
                    target = seen
            elif scene != scene_was and scene == "screen":
                target = now.copy()
        else:
            black_since = None

        if scene == "music":
            target = music_colours(sound, t)
        elif scene == "idle":
            target = idle_colours(t, use["brightness"])
        elif scene == "white":
            target = np.ones((ZONES, 3))

        shown = target
        if scene == "screen" and sound.playing:
            shown = target * (1 - use["pulse"] + use["pulse"] * sound.bands[0])
        if scene != "idle":
            shown = shown * use["brightness"]
            shown = shown / np.maximum(shown.max(axis=1, keepdims=True), 1)   # brighter, same colour

        if scene != scene_was:
            what = {"screen": "following the screen", "music": "moving with the sound",
                    "idle": "idle colours", "white": "normal white light"}[scene]
            print(f"\nLights: {what}" + (f"  ({app})" if app else "  (video in a window)" if scene == "screen" and window else ""))
            scene_was = scene

        now = now + (shown - now) * np.where(shown > now, 1 - (1 - RISE) ** use["speed"], 1 - (1 - FALL) ** use["speed"])
        if control:
            control.colours(now * args.brightness, scene, sound.bands)
        try:
            lights.show(now * args.brightness)
        except OSError as e:
            print(f"\nLost the case lights ({e}). Trying again...")
            if control:
                return
            while not lights.connect():
                time.sleep(3)
        time.sleep(max(0, 1 / FPS - (time.time() - tick)))


def main():
    p = argparse.ArgumentParser(description="NZXT H710i lights that follow movies, games and music")
    p.add_argument("--mode", choices=["auto", "screen", "music", "idle"], default="auto")
    p.add_argument("--test", action="store_true", help="show red, green, blue, white and stop")
    p.add_argument("--simulate", action="store_true", help="draw the lights here instead of on the case")
    p.add_argument("--brightness", type=float, default=BRIGHTNESS, help="0 to 1")
    p.add_argument("--monitor", type=int, default=None, help="0 = first monitor, 1 = second")
    p.add_argument("--flip", action="store_true", help="swap left and right")
    p.add_argument("--details", action="store_true", help="log what the lights see during video")
    args = p.parse_args()

    if sys.platform == "win32":
        try:                                          # real pixel sizes on scaled displays
            ctypes.windll.user32.SetProcessDpiAwarenessContext(ctypes.c_void_p(-4))
        except Exception:
            pass

    lights = PretendLights() if args.simulate else CaseLights()
    if not lights.connect():
        print("Could not open the case's light controller.")
        print("NZXT devices seen:", ", ".join(lights.found) or "none")
        print("Quit NZXT CAM from the system tray and try again. If it still fails, check that")
        print("the controller's USB cable is plugged into the motherboard.")
        sys.exit(1)
    print(f"Connected: {lights.name}, LEDs per channel: {[n for _, n in lights.channels]}")
    try:
        light_test(lights) if args.test else run(lights, args)
    except KeyboardInterrupt:
        print("\nStopped. Open NZXT CAM to go back to its lighting.")


if __name__ == "__main__":
    main()
