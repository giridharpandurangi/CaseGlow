"""
CaseGlow tray app: an icon by the clock with Settings, Pause and Quit.

Run:  .venv\\Scripts\\pythonw.exe app.py     (or double-click start.cmd)

The lights themselves are in case_lights.py. This file adds the icon, the settings window and
starting with Windows. It never closes or changes NZXT CAM: while CAM is running, it waits.
"""

import argparse
import ctypes
import os
import queue
import sys
import threading
import time
import traceback
from ctypes import wintypes as w

import case_lights as core
import wiz

HERE = os.path.dirname(os.path.abspath(__file__))
APP = "CaseGlow"
RUN_KEY = r"Software\Microsoft\Windows\CurrentVersion\Run"
APPROVED_KEY = r"Software\Microsoft\Windows\CurrentVersion\Explorer\StartupApproved\Run"
RUN_NAME = "CaseLights"                               # the first name; changing it would undo "Start with Windows"


# ------------------------------------------------------------------ Windows ---
def cam_running():
    """True while NZXT CAM is open. Only looks at the list of programs."""
    class Entry(ctypes.Structure):
        _fields_ = [("dwSize", w.DWORD), ("cntUsage", w.DWORD), ("pid", w.DWORD),
                    ("heap", ctypes.c_size_t), ("module", w.DWORD), ("threads", w.DWORD),
                    ("parent", w.DWORD), ("priority", w.LONG), ("flags", w.DWORD),
                    ("name", w.WCHAR * 260)]
    k = ctypes.WinDLL("kernel32")
    k.CreateToolhelp32Snapshot.restype = w.HANDLE
    k.Process32FirstW.argtypes = k.Process32NextW.argtypes = [w.HANDLE, ctypes.POINTER(Entry)]
    k.CloseHandle.argtypes = [w.HANDLE]
    snap, e = k.CreateToolhelp32Snapshot(2, 0), Entry()
    e.dwSize = ctypes.sizeof(Entry)
    more = k.Process32FirstW(snap, ctypes.byref(e))
    found = False
    while more and not found:
        found = e.name.lower() in ("nzxt cam.exe", "cam.exe")
        more = k.Process32NextW(snap, ctypes.byref(e))
    k.CloseHandle(snap)
    return found


def startup_command():
    return f'"{os.path.join(os.path.dirname(sys.executable), "pythonw.exe")}" "{os.path.join(HERE, "app.py")}"'


def starts_with_windows():
    import winreg
    try:
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, RUN_KEY) as key:
            if winreg.QueryValueEx(key, RUN_NAME)[0] != startup_command():
                return False
    except OSError:
        return False
    try:                                              # switched off in Task Manager?
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, APPROVED_KEY) as key:
            return not winreg.QueryValueEx(key, RUN_NAME)[0][0] & 1
    except (OSError, IndexError, TypeError):
        return True


def set_start_with_windows(on):
    import winreg
    with winreg.CreateKey(winreg.HKEY_CURRENT_USER, RUN_KEY) as key:
        if on:
            winreg.SetValueEx(key, RUN_NAME, 0, winreg.REG_SZ, startup_command())
        else:
            try:
                winreg.DeleteValue(key, RUN_NAME)
            except FileNotFoundError:
                pass
    if on:
        try:
            with winreg.OpenKey(winreg.HKEY_CURRENT_USER, APPROVED_KEY, 0, winreg.KEY_SET_VALUE) as key:
                winreg.DeleteValue(key, RUN_NAME)
        except OSError:
            pass


# ----------------------------------------------------------------- settings ---
HEADER = '''# CaseGlow settings. The app's settings window writes this file; you can also edit it here.
# Save it and the lights change within a second.
#
#   brightness       1.0 = normal, 0.5 = half, up to 2.0
#   colour_strength  1.0 = as on screen, higher = more vivid, up to 3.0
#   speed            1.0 = normal, 2.0 = reacts faster, 0.5 = slower and smoother
#   pulse            how much bass moves the brightness, 0 = off, up to 1.0
#   effects          games only: how strongly spells and explosions flash the lights,
#                    0 = off, up to 3.0
#   look_from        games only: part of the screen height to follow, to skip a game's panels
#   look_to          (0 = top, 1 = bottom)
#
# [white]: on = true switches every effect off and gives plain white light.
#
# [wiz]: on = true lets WiZ bulbs on your network follow videos and games, and music = true
# also music. When nothing is playing they go back to their normal setting.
#
# [games] is for every game. A [game."program.exe"] section changes only that game.

# Windows whose title contains one of these count as video when not full screen
'''
SECTIONS = {
    "video": ("brightness", "colour_strength", "speed", "pulse"),
    "games": ("brightness", "colour_strength", "speed", "pulse", "effects"),
    "music": ("brightness", "speed"),
    "idle": ("brightness",),
    "wiz": ("brightness", "pulse"),
    "white": ("brightness",),
}
GAME_KEYS = ("brightness", "colour_strength", "speed", "pulse", "effects", "look_from", "look_to")


FIRST_GAMES = {                                       # skip these games' panels at the screen edges
    "dota2.exe": {"effects": 0.6, "look_from": 0.07, "look_to": 0.76},
    "PathOfExileSteam.exe": {"look_to": 0.8},
}


def quoted(text):
    out = "".join(c if c.isprintable() else " " for c in text)
    return '"' + out.replace("\\", "\\\\").replace('"', '\\"') + '"'


def write_settings(settings):
    """Write everything back to settings.toml in one go, so a crash cannot leave half a file."""
    lines = [HEADER + "video_windows = [" + ", ".join(quoted(t) for t in settings.video_titles()) + "]"]
    for name, keys in SECTIONS.items():
        values = settings.get(name)
        lines += ["", f"[{name}]"] + [f"{k} = {round(values[k], 2)}" for k in keys]
        if name == "wiz":
            use = settings.wiz()
            lines += [f"on = {str(use['on']).lower()}", f"music = {str(use['music']).lower()}"]
    lines.append(f"on = {str(settings.white()).lower()}")          # [white] is the last section above
    for name in settings.named_games().values():
        own = settings._section("game", name)
        lines += ["", f"[game.{quoted(name)}]"] + [f"{k} = {round(own[k], 2)}" for k in GAME_KEYS if k in own]
    spare = settings.path + ".new"
    with open(spare, "w", encoding="utf-8", newline="\n") as f:
        f.write("\n".join(lines) + "\n")
    os.replace(spare, settings.path)


def first_settings(settings):
    """On the first start there is no settings.toml yet, so write one with the normal values."""
    if not os.path.exists(settings.path):
        settings.data = {"game": {name: dict(own) for name, own in FIRST_GAMES.items()}}
        write_settings(settings)


# --------------------------------------------------------------- the lights ---
class Lights(threading.Thread):
    """Runs the lights in the background and does what the icon and window ask."""
    def __init__(self, make=core.CaseLights):
        super().__init__(daemon=True)
        self.make, self.screen, self.sound = make, None, core.Sound()
        self.wiz = wiz.Wiz(core.SETTINGS.wiz)
        self.paused = self.stopping = self.test = False
        self.status, self.last_game = "Starting", ""
        self._cam, self._cam_at = False, 0.0

    def cam(self):
        if time.time() >= self._cam_at:
            self._cam, self._cam_at = cam_running(), time.time() + 2
        return self._cam

    def leave(self):                                  # asked by core.run on every update
        return self.paused or self.stopping or self.test or self.cam()

    def seen(self, scene, app, game):                 # told by core.run on every update
        if game:
            self.last_game = app
        self.status = {"screen": f"Following {app or 'a video window'}", "music": "Moving with the sound",
                       "idle": "Nothing playing", "white": "Normal white light, effects are off"}[scene]

    def colours(self, zones, scene, bands):                  # given by core.run on every update
        self.wiz.follow(zones, scene, bands)

    def run(self):
        core.SETTINGS.refresh()
        self.sound.start()
        self.wiz.start()
        args = argparse.Namespace(mode="auto", monitor=None, flip=False, brightness=1.0)
        lights = None
        while not self.stopping:
            try:
                if self.cam():
                    if lights:                        # CAM has the lights now, so do not touch them
                        lights.dev.close()
                        lights = None
                    self.status = "Waiting: NZXT CAM is running. Quit it to use these lights"
                elif self.paused:
                    if lights:
                        lights.close()
                        lights = None
                    self.status = "Paused, lights off"
                else:
                    if lights is None:
                        lights = self.make()
                        if not lights.connect():
                            lights, self.status = None, "Cannot find the case's light controller"
                            self.rest(3)
                            continue
                        print(f"Connected: {lights.name}, LEDs per channel: {[n for _, n in lights.channels]}")
                    if self.test:
                        self.status = "Colour test: red, green, blue, white, then a moving dot"
                        core.light_test(lights)
                        self.test = False
                    core.run(lights, args, control=self)
                    if not self.leave():              # the controller stopped answering
                        lights = None
                        self.rest(2)
                    continue
            except Exception:
                traceback.print_exc()
                self.status, self.test, lights = "Something went wrong, trying again (see lights.log)", False, None
                self.rest(3)
            self.rest(0.3)
        if lights:
            lights.close()
        self.wiz.stopping = True
        self.wiz.join(2)

    def rest(self, seconds):
        end = time.time() + seconds
        while time.time() < end and not self.stopping:
            time.sleep(0.1)


# ----------------------------------------------------------------- the icon ---
def picture(paused=False, white=False, size=64):
    import colorsys
    from PIL import Image, ImageDraw
    img = Image.new("RGBA", (size, size), (0, 0, 0, 0))
    draw = ImageDraw.Draw(img)
    draw.rounded_rectangle((size * .14, 1, size * .86, size - 2), size // 9, fill=(32, 34, 40, 255), outline=(150, 155, 165, 255), width=max(1, size // 24))
    for i in range(7):
        r, g, b = colorsys.hsv_to_rgb(i / 8, 0 if paused or white else 0.85, 0.45 if paused else 1)
        y = size * (.16 + i * .1)
        draw.rounded_rectangle((size * .32, y, size * .68, y + size * .07), 2, fill=(int(r * 255), int(g * 255), int(b * 255), 255))
    return img


# --------------------------------------------------------------- the window ---
SLIDERS = (            # key, label, lowest, highest, what it does
    ("brightness", "Brightness", 0, 2, "1.0 is normal"),
    ("colour_strength", "Colour strength", 0, 3, "Higher is more vivid"),
    ("speed", "Speed", 0.2, 3, "Higher reacts faster, lower is smoother"),
    ("pulse", "Bass pulse", 0, 1, "0 turns it off"),
    ("effects", "Ability flash", 0, 3, "How strongly spells and explosions show. 0 turns it off"),
    ("look_from", "Skip top of screen", 0, 0.5, "Leaves out a game's top bar"),
    ("look_to", "Skip bottom of screen", 0, 0.5, "Leaves out a game's bottom panel"),
)
GENERAL = {"Videos": "video", "All games": "games", "Music": "music", "Nothing playing": "idle", "WiZ lights": "wiz", "Normal white light": "white"}


class Window:
    def __init__(self, root, lights, settings):
        import tkinter as tk
        from tkinter import ttk
        self.tk, self.ttk, self.root, self.lights, self.settings = tk, ttk, root, lights, settings
        self.waiting, self.loading, self.rows = None, False, {}
        root.title(APP)
        root.resizable(False, False)
        root.protocol("WM_DELETE_WINDOW", root.withdraw)
        s = root.winfo_fpixels("1i") / 96
        pad, wide = int(14 * s), int(250 * s)
        style = ttk.Style(root)
        style.configure("Hint.TLabel", foreground="#666666")
        style.configure("Head.TLabel", font=("Segoe UI Semibold", 11))
        box = ttk.Frame(root, padding=pad)
        box.grid()

        top = ttk.Frame(box)
        top.grid(sticky="ew")
        top.columnconfigure(0, weight=1)
        self.status = ttk.Label(top, style="Head.TLabel", wraplength=int(400 * s))
        self.status.grid(row=0, column=0, sticky="w")
        self.pause = ttk.Button(top, command=self.toggle_pause, width=9)
        self.pause.grid(row=0, column=1, sticky="e", padx=(pad, 0))

        self.white_on = tk.BooleanVar(root)
        ttk.Checkbutton(box, text="Normal white light (turns off all colours, sound and flashes)", variable=self.white_on,
                        command=lambda: self.set_white(self.white_on.get())).grid(sticky="w", pady=(pad, 0))

        ttk.Separator(box).grid(sticky="ew", pady=pad)
        pick = ttk.Frame(box)
        pick.grid(sticky="ew")
        ttk.Label(pick, text="Settings for").grid(row=0, column=0, padx=(0, pad // 2))
        self.choice = ttk.Combobox(pick, state="readonly", width=30)
        self.choice.grid(row=0, column=1)
        self.choice.bind("<<ComboboxSelected>>", lambda _: self.load())
        self.add = ttk.Button(pick, command=self.add_game)
        self.add.grid(row=0, column=2, padx=(pad // 2, 0))
        self.remove = ttk.Button(pick, text="Remove", command=self.remove_game)
        self.remove.grid(row=0, column=3, padx=(pad // 2, 0))

        grid = ttk.Frame(box)
        grid.grid(sticky="ew", pady=(pad, 0))
        for i, (key, label, low, high, hint) in enumerate(SLIDERS):
            name = ttk.Label(grid, text=label)
            bar = ttk.Scale(grid, from_=low, to=high, length=wide, command=lambda v, k=key: self.moved(k, v))
            value = ttk.Label(grid, width=6, anchor="e")
            note = ttk.Label(grid, text=hint, style="Hint.TLabel")
            for col, part in enumerate((name, bar, value)):
                part.grid(row=2 * i, column=col, sticky="w", padx=(0, pad))
            note.grid(row=2 * i + 1, column=1, columnspan=2, sticky="w", pady=(0, pad // 2))
            self.rows[key] = (bar, value, (name, bar, value, note))

        ttk.Separator(box).grid(sticky="ew", pady=pad)
        ttk.Label(box, text="Video windows: names to look for in a window's title, with commas between them").grid(sticky="w")
        self.titles = ttk.Entry(box, width=60)
        self.titles.grid(sticky="ew", pady=(pad // 3, pad))
        self.titles.bind("<KeyRelease>", lambda _: self.save_soon())
        self.wiz_on, self.wiz_music = tk.BooleanVar(root), tk.BooleanVar(root)
        bulbs = ttk.Frame(box)
        bulbs.grid(sticky="ew", pady=(0, pad // 2))
        ttk.Checkbutton(bulbs, text="WiZ lights follow videos and games", variable=self.wiz_on, command=self.toggle_wiz).grid(row=0, column=0, sticky="w")
        self.wiz_also = ttk.Checkbutton(bulbs, text="and music", variable=self.wiz_music, command=self.toggle_wiz)
        self.wiz_also.grid(row=0, column=1, padx=pad)
        self.wiz_note = ttk.Label(bulbs, style="Hint.TLabel")
        self.wiz_note.grid(row=1, column=0, columnspan=2, sticky="w")
        self.boot = tk.BooleanVar(root)
        ttk.Checkbutton(box, text="Start with Windows", variable=self.boot, command=self.toggle_boot).grid(sticky="w")
        low = ttk.Frame(box)
        low.grid(sticky="ew", pady=(pad, 0))
        ttk.Button(low, text="Test colours", command=self.start_test).grid(row=0, column=0)
        ttk.Button(low, text="Open settings file", command=lambda: os.startfile(settings.path)).grid(row=0, column=1, padx=pad // 2)
        self.note = ttk.Label(box, style="Hint.TLabel", wraplength=int(480 * s))
        self.note.grid(sticky="w", pady=(pad // 2, 0))
        self.refresh()

    # ---- what is chosen
    def games(self):
        return self.settings.named_games()

    def section(self):
        """("video", "") or ("games", "") and so on; a single game gives ("game", its name)."""
        c = self.choice.get()
        return (GENERAL[c], "") if c in GENERAL else ("game", c)

    def show(self):
        self.flush()
        self.reread()
        names = list(GENERAL) + list(self.games().values())
        self.choice["values"] = names
        if self.choice.get() not in names:
            self.choice.set("All games")
        self.titles.delete(0, "end")
        self.titles.insert(0, ", ".join(self.settings.video_titles()))
        self.boot.set(starts_with_windows())
        self.white_on.set(self.settings.white())
        self.wiz_on.set(self.settings.wiz()["on"])
        self.wiz_music.set(self.settings.wiz()["music"])
        self.load()
        self.root.deiconify()
        self.root.lift()
        self.root.focus_force()

    def reread(self):
        self.settings.next = 0
        self.settings.refresh()

    def load(self):
        """Put the chosen section's values on the sliders."""
        self.flush()
        self.loading = True
        kind, game = self.section()
        values = self.settings.get("games" if game else kind, game)
        keys = GAME_KEYS if game else SECTIONS[kind]
        for key, (bar, _, parts) in self.rows.items():
            for part in parts:
                part.grid() if key in keys else part.grid_remove()
            bar.set(1 - values[key] if key == "look_to" else values[key])
            self.label(key)
        self.loading = False
        self.remove.grid() if game else self.remove.grid_remove()

    def label(self, key):
        v = float(self.rows[key][0].get())
        self.rows[key][1]["text"] = f"{v * 100:.0f}%" if key.startswith("look") else f"{v:.2f}"

    # ---- changes
    def moved(self, key, _):
        self.label(key)
        if not self.loading:
            self.save_soon(key)

    def save_soon(self, key=None):
        self.changed = getattr(self, "changed", set()) | ({key} if key else set())
        if self.waiting:
            self.root.after_cancel(self.waiting)
        self.waiting = self.root.after(250, self.save)
        self.waiting_for = self.section()

    def flush(self):
        """Save a change that is still waiting, before anything else is chosen."""
        if self.waiting:
            self.root.after_cancel(self.waiting)
            self.save()

    def save(self):
        self.waiting = None
        self.reread()                                 # keep edits made in the file meanwhile
        kind, game = self.waiting_for
        part = self.settings.data.setdefault("game", {}).setdefault(game, {}) if game else self.settings.data.setdefault(kind, {})
        for key in self.changed:
            v = round(float(self.rows[key][0].get()), 2)
            part[key] = round(1 - v, 2) if key == "look_to" else v
        self.changed = set()
        self.settings.data["video_windows"] = [t.strip() for t in self.titles.get().split(",") if t.strip()]
        self.write()

    def write(self):
        try:
            write_settings(self.settings)
            self.note["text"] = ""
        except OSError as e:
            self.note["text"] = f"Could not save the settings: {e}"
        self.reread()

    def add_game(self):
        game = self.lights.last_game
        self.flush()
        self.reread()
        self.settings.data.setdefault("game", {})[game] = {}
        self.write()
        self.choice.set(game)
        self.show()

    def remove_game(self):
        self.flush()
        self.reread()
        self.settings.data.get("game", {}).pop(self.section()[1], None)
        self.write()
        self.choice.set("All games")
        self.show()

    def toggle_pause(self):
        self.lights.paused = not self.lights.paused

    def set_white(self, on):
        self.flush()
        self.reread()
        self.settings.data.setdefault("white", {})["on"] = on
        self.write()
        self.white_on.set(self.settings.white())
        if on:
            self.lights.paused = False                # white light, not darkness

    def toggle_wiz(self):
        self.flush()
        self.reread()
        self.settings.data.setdefault("wiz", {}).update(on=self.wiz_on.get(), music=self.wiz_music.get())
        self.write()

    def toggle_boot(self):
        try:
            set_start_with_windows(self.boot.get())
            self.note["text"] = ("CaseGlow will start when you sign in. If NZXT CAM also starts with Windows, turn it off in "
                                 "Task Manager > Startup apps, or these lights will wait for it." if self.boot.get() else "")
        except OSError as e:
            self.note["text"] = f"Windows did not accept the change: {e}"
        self.boot.set(starts_with_windows())

    def start_test(self):
        self.lights.paused, self.lights.test = False, True

    def refresh(self):
        """Keep the top line and the Add button up to date."""
        text = "Resume" if self.lights.paused else "Pause"
        if self.status["text"] != self.lights.status:
            self.status["text"] = self.lights.status
        if self.pause["text"] != text:
            self.pause["text"] = text
        self.wiz_also.state(["!disabled" if self.wiz_on.get() else "disabled"])
        if self.wiz_note["text"] != self.lights.wiz.status:
            self.wiz_note["text"] = self.lights.wiz.status
        game = self.lights.last_game
        if game and game.lower() not in self.games():
            self.add["text"] = f"Add {game}"
            self.add.grid()
        else:
            self.add.grid_remove()


# ---------------------------------------------------------------- start here ---
def main():
    k = ctypes.WinDLL("kernel32", use_last_error=True)
    k.CreateEventW.restype = w.HANDLE
    k.SetEvent.argtypes = [w.HANDLE]
    k.WaitForSingleObject.argtypes = [w.HANDLE, w.DWORD]
    open_event = k.CreateEventW(None, False, False, "CaseLightsShowSettings")
    if ctypes.get_last_error() == 183:                # already running: show its window instead
        k.SetEvent(open_event)
        return
    log = open(os.path.join(HERE, "lights.log"), "w", encoding="utf-8", buffering=1)
    sys.stdout = sys.stderr = log
    ctypes.windll.user32.SetProcessDpiAwarenessContext(ctypes.c_void_p(-4))

    import tkinter as tk
    import pystray
    from PIL import ImageTk
    settings = core.Settings()
    first_settings(settings)
    settings.refresh()
    lights = Lights()
    lights.start()
    root = tk.Tk()
    root.withdraw()
    root.icon_image = ImageTk.PhotoImage(picture())
    root.iconphoto(True, root.icon_image)
    window = Window(root, lights, settings)
    asks = queue.Queue()                              # the icon runs in its own thread
    item = pystray.MenuItem
    icon = pystray.Icon(APP, picture(), APP, pystray.Menu(
        item("Settings", lambda: asks.put("show"), default=True),
        item("Normal white light", lambda: asks.put("white"), checked=lambda _: settings.white()),
        item(lambda _: "Resume" if lights.paused else "Pause", lambda: asks.put("pause")),
        item("Quit", lambda: asks.put("quit"))))
    icon.run_detached()
    shown = [None]

    def tick():
        if k.WaitForSingleObject(open_event, 0) == 0:
            asks.put("show")
        while not asks.empty():
            ask = asks.get()
            if ask == "show":
                window.show()
            elif ask == "white":
                window.reread()
                window.set_white(not settings.white())
            elif ask == "pause":
                window.toggle_pause()
            else:
                window.flush()
                lights.stopping = True
                lights.join(4)
                icon.stop()
                root.destroy()
                return
        now = ((lights.paused, settings.white()), lights.status)
        if now != shown[0]:
            if shown[0] is None or shown[0][0] != now[0]:
                icon.icon = picture(*now[0])
                icon.update_menu()
            icon.title = f"{APP}: {lights.status}"[:120]
            shown[0] = now
        if root.state() != "withdrawn":
            window.refresh()
        root.after(200, tick)

    tick()
    if "--settings" in sys.argv:
        window.show()
    root.mainloop()


if __name__ == "__main__":
    main()
