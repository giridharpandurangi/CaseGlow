"""
Lets WiZ bulbs on the home network follow the same colours as the case.

Talks to the bulbs directly on the local network (UDP port 38899), with no account or internet.
A bulb that is off stays off. When the sync stops, each bulb goes back to how it was before.
"""

import json
import os
import socket
import threading
import time

import numpy as np

PORT = 38899
HERE = os.path.dirname(os.path.abspath(__file__))
KEEP = os.path.join(HERE, "wiz_state.json")   # how the bulbs were, in case the PC stops suddenly
EVERY = 0.1                                   # seconds between colour changes; bulbs cannot do more


def one_colour(zones):
    """The bulb has one colour, so blend the strips' colours, with bright parts counting more."""
    zones = np.clip(np.asarray(zones, float), 0, 1)
    weight = zones.max(1) ** 2 + 1e-6
    return (zones * weight[:, None]).sum(0) / weight.sum()


class Beat:
    """Turns the sound into 0 (between beats) to 1 (on a beat), whatever the music's own loudness.
    It rises at once and fades over about a third of a second, so fast music does not strobe."""
    def __init__(self):
        self.low, self.high, self.level, self.at = 0.0, 0.5, 0.0, 0.0

    def hear(self, bands, now):
        gap, self.at = min(now - self.at, 0.5), now
        loud = max(float(bands[0]), 0.6 * float(bands[1]))
        self.low += (loud - self.low) * (min(1, gap * 8) if loud < self.low else min(1, gap * 0.4))
        self.high += (loud - self.high) * (min(1, gap * 20) if loud > self.high else min(1, gap * 0.3))
        hit = np.clip((loud - self.low) / max(self.high - self.low, 0.12), 0, 1) ** 1.5 if loud > 0.03 else 0.0
        self.level = max(float(hit), self.level * float(np.exp(-gap / 0.22)))
        return self.level


def with_beat(zones, scene, beat, pulse):
    """The bulb's colour with the sound on top. pulse: 0 = no sound, 1 = strongest."""
    if scene == "music":                      # nearly dark between beats, full on them
        colour = np.asarray(zones[int(np.argmax(np.max(zones, 1)))], float)
        level = 1 - 0.92 * pulse * (1 - beat)
        return colour / max(float(colour.max()), 1e-6) * level
    colour = one_colour(zones)                # the picture's colour, brighter on bass hits
    base = float(colour.max())
    calm = base * (1 - 0.35 * pulse)
    level = calm + (max(base, 0.9 * pulse) - calm) * beat * pulse
    return colour / base * level if base > 0.02 else colour


def colour_command(colour, brightness=1.0):
    """Turn a 0..1 colour into the bulb's red, green, blue and dimming values."""
    level = min(1.0, float(max(colour)) * brightness)
    shade = np.asarray(colour) / max(float(max(colour)), 1e-6)
    faint = min(1.0, level / 0.1)             # the bulb cannot dim below 10%, so fade the colour too
    r, g, b = (max(1, int(round(255 * faint * float(c) ** 2.2))) for c in shade)
    return {"r": r, "g": g, "b": b, "dimming": max(10, int(round(level * 100)))}


def restore_command(pilot):
    """The command that puts a bulb back to an earlier getPilot answer."""
    if pilot.get("sceneId"):
        keys = ("sceneId", "speed", "dimming")
    elif "temp" in pilot:
        keys = ("temp", "dimming")
    else:
        keys = ("r", "g", "b", "c", "w", "dimming")
    return {k: pilot[k] for k in keys if k in pilot}


def shows(pilot, command):
    """True if a getPilot answer says the bulb is doing what the command asked."""
    return bool(command) and all(pilot.get(k) == v for k, v in command.items())


class Bulb:
    def __init__(self, address):
        self.address, self.pilot, self.pilot_at, self.heard = address, {}, 0.0, 0.0
        self.before, self.following, self.sent, self.ask_at, self.normal = None, False, None, 0.0, None
        self.sent_at = self.asked = self.back_at = self.back_from = 0.0


class Wiz(threading.Thread):
    def __init__(self, settings, keep=KEEP, targets=None):
        super().__init__(daemon=True)
        self.settings, self.keep, self.targets = settings, keep, targets
        self.bulbs, self.stopping, self.find_at = {}, False, 0.0
        self.latest, self.beat, self.peak = (0.0, None, "idle"), Beat(), 0.0
        try:
            with open(keep, encoding="utf-8") as f:
                self.left = {k: v for k, v in json.load(f).items() if isinstance(v, dict)}
        except (OSError, ValueError, AttributeError):
            self.left = {}

    # ---- called by the lights
    def follow(self, zones, scene, bands=(0, 0, 0)):
        now = time.time()
        self.peak = max(self.peak, self.beat.hear(bands, now))   # keep a beat until it has been sent
        self.latest = (now, np.array(zones), scene)

    @property
    def status(self):
        n = len(self.bulbs)
        if not self.settings()["on"]:
            return "Off"
        if not n:
            return "Looking for WiZ lights on your network"
        off = sum(not b.pilot.get("state") for b in self.bulbs.values())
        return f"{n} light{'s' * (n != 1)} found" + (f", {off} switched off" if off else "")

    # ---- the network
    def run(self):
        while not self.stopping:
            try:
                with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as self.sock:
                    self.sock.setsockopt(socket.SOL_SOCKET, socket.SO_BROADCAST, 1)
                    self.sock.bind(("", 0))
                    self.sock.setblocking(False)
                    while not self.stopping:
                        self.step(time.time())
                        time.sleep(0.03)
                    self.release(time.time())
            except OSError as e:
                print(f"WiZ: network problem, trying again ({e})", flush=True)
                time.sleep(3)

    def send(self, address, method, params):
        try:
            self.sock.sendto(json.dumps({"method": method, "params": params}).encode(), address)
        except OSError:
            pass                              # e.g. Wi-Fi is down for a moment

    def broadcast(self):
        if self.targets:
            return self.targets
        mine = {i[4][0] for i in socket.getaddrinfo(socket.gethostname(), None, socket.AF_INET)}
        home = [a for a in mine if a.startswith(("192.168.", "10.")) or (a.startswith("172.") and 16 <= int(a.split(".")[1]) < 32)]
        return [("255.255.255.255", PORT)] + [(a.rsplit(".", 1)[0] + ".255", PORT) for a in home]

    def listen(self, now):
        for _ in range(50):
            try:
                data, address = self.sock.recvfrom(4096)
            except BlockingIOError:
                return
            except ConnectionResetError:      # Windows reports an unreachable bulb this way
                continue
            try:
                msg = json.loads(data)
                method, result = msg.get("method"), msg.get("result")
            except (ValueError, AttributeError):
                continue
            if not isinstance(result, dict):
                continue
            if method == "getPilot" and isinstance(result.get("mac"), str):
                bulb = self.bulbs.setdefault(result["mac"], Bulb(address))
                bulb.address, bulb.heard = address, now
                bulb.pilot, bulb.pilot_at = result, now
                if result["mac"] in self.left and not bulb.following:
                    bulb.before = self.left.pop(result["mac"])
            else:
                for bulb in self.bulbs.values():
                    if bulb.address == address:
                        bulb.heard = now

    def step(self, now):
        use = self.settings()
        self.listen(now)
        at, zones, scene = self.latest
        want = use["on"] and now - at < 1.5 and (scene == "screen" or (scene == "music" and use["music"]))
        if (use["on"] or self.left) and now >= self.find_at:
            self.find_at = now + (30 if self.bulbs else 5)
            for target in self.broadcast():
                self.send(target, "getPilot", {})
        beat_sent = False
        for mac, bulb in list(self.bulbs.items()):
            if now - bulb.heard > 60 and not bulb.following:
                if bulb.before:
                    self.left[mac] = bulb.before      # put it back when it is on the network again
                del self.bulbs[mac]
                continue
            if (use["on"] or bulb.before) and now >= bulb.ask_at:
                bulb.ask_at = now + 3
                self.send(bulb.address, "getPilot", {})
            is_on = bulb.pilot.get("state") is True
            if want and is_on and now - bulb.pilot_at < 15:
                if not bulb.following:
                    if not bulb.before:       # never take one of our own colours for the normal setting
                        ours = bulb.normal and shows(bulb.pilot, bulb.sent)
                        bulb.before = bulb.normal if ours else dict(bulb.pilot)
                    bulb.following, bulb.sent, bulb.sent_at, bulb.back_at = True, None, 0.0, 0.0
                    self.remember()
                command = colour_command(with_beat(zones, scene, self.peak, use["pulse"]), use["brightness"])
                if command != bulb.sent or now - bulb.sent_at > 2:
                    # A colour would switch a bulb back on, so first ask whether it is still on.
                    if bulb.pilot_at > bulb.asked > bulb.sent_at and now - bulb.pilot_at < 0.1:
                        if now - bulb.sent_at >= EVERY:
                            self.send(bulb.address, "setPilot", command)
                            bulb.sent, bulb.sent_at, beat_sent = command, now, True
                    elif now - bulb.sent_at >= EVERY - 0.04 and (bulb.asked <= bulb.sent_at or now - bulb.asked > 0.25):
                        self.send(bulb.address, "getPilot", {})
                        bulb.asked = now
            elif bulb.following and not is_on:
                bulb.following = False        # switched off by someone: leave it off
            elif bulb.before and is_on and not want:
                self.put_back(bulb, now)

        if beat_sent or not want:
            self.peak = self.beat.level

    def put_back(self, bulb, now):
        """Called again and again until the bulb itself says it is back to normal, as messages can get
        lost on Wi-Fi. Until then its normal setting is not forgotten."""
        command = restore_command(bulb.before)
        if not bulb.back_at:
            bulb.following, bulb.back_from = False, now
        changed = now - bulb.back_from > 5 and not shows(bulb.pilot, bulb.sent)     # by someone else
        if bulb.back_at and bulb.pilot_at > bulb.back_at and (shows(bulb.pilot, command) or changed):
            bulb.normal, bulb.before, bulb.back_at = bulb.before, None, 0.0
            self.remember()
        elif now - bulb.back_at > 0.3:
            self.send(bulb.address, "setPilot", command)
            self.send(bulb.address, "getPilot", {})
            bulb.back_at = now

    def release(self, now):
        end = now + 1.5
        while now < end:
            self.listen(now)
            waiting = [b for b in self.bulbs.values() if b.before and b.pilot.get("state") is True]
            if not waiting:
                break
            for bulb in waiting:
                self.put_back(bulb, now)
            time.sleep(0.03)
            now = time.time()
        self.remember()

    def remember(self):
        """Keep the bulbs' normal settings on disk until they have been put back."""
        data = dict(self.left) | {m: b.before for m, b in self.bulbs.items() if b.before}
        try:
            if data:
                with open(self.keep, "w", encoding="utf-8") as f:
                    json.dump(data, f)
            elif os.path.exists(self.keep):
                os.remove(self.keep)
        except OSError as e:
            print(f"WiZ: could not save the bulbs' normal settings ({e})", flush=True)
