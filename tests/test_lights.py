"""Run with:  .venv\\Scripts\\python.exe -m unittest discover tests      (no NZXT hardware needed)"""
import os
import sys
import tempfile
import time
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import numpy as np
import app
import case_lights as core


class Device:
    """Stands in for the USB controller."""
    def __init__(self, reply=b""):
        self.sent, self.reply = [], reply

    def write(self, data):
        self.sent.append(bytes(data))
        return len(data)

    def read(self, size, wait):
        return list(self.reply)

    def close(self):
        self.closed = True


def flat(rgb):
    return np.tile(np.array(rgb, np.float32), (54, 96, 1))


class Packets(unittest.TestCase):
    def test_v1(self):
        lights = core.CaseLights()
        lights.dev, lights.v1 = Device(bytes([4] + [0] * 15 + [0, 2, 0, 0, 0])), True
        lights.channels = lights._find_leds_v1()
        self.assertEqual(lights.channels, [(0, 20)])
        self.assertEqual(lights.dev.sent, [])                      # finding LEDs sends nothing
        rgb = np.zeros((20, 3))
        rgb[0], rgb[19] = (1, 0, 0), (0, 0, 1)
        lights.show(rgb)
        first, second = lights.dev.sent
        self.assertEqual((len(first), len(second)), (65, 65))
        self.assertEqual(first[:8], bytes([2, 0x4B, 0, 0, 0, 0, 255, 0]))      # green, RED, blue
        self.assertEqual(first[62:], bytes([0, 0, 255]))
        self.assertEqual(second[:4], bytes([3, 0, 0, 255]))

    def test_v2(self):
        lights = core.CaseLights()
        lights.dev, lights.channels = Device(), [(1, 40)]
        lights.show(np.ones((8, 3)))
        self.assertEqual([p[:3].hex() for p in lights.dev.sent], ["221002", "221102", "22a002"])
        self.assertTrue(all(len(p) == 64 for p in lights.dev.sent))

    def test_only_lighting_commands(self):
        for v1 in (True, False):
            lights = core.CaseLights()
            lights.dev, lights.v1, lights.channels = dev, _, _ = Device(), v1, [(0, 40)]
            lights._find_leds_v1() if v1 else lights._find_leds()
            lights.show(np.ones((8, 3)))
            lights.close()
            allowed = {b"\x02\x4b", b"\x03\xff", b"\x03\x00"} if v1 else {b"\x20\x03", b"\x22\x10", b"\x22\x11", b"\x22\xa0"}
            self.assertLessEqual({p[:2] for p in dev.sent}, allowed)


class Colours(unittest.TestCase):
    def test_small_icons_do_not_take_over_games(self):
        px = flat((.35, .47, .2))
        px[20:26, 40:46] = (1, 0, 0)
        out = core.game_colours(px)
        self.assertTrue((out.argmax(1) == 1).all())

    def test_left_and_right(self):
        px = flat((1, 0, 0))
        px[:, 48:] = (0, 0, 1)
        for pick in (core.screen_colours, core.game_colours):
            out = pick(px)
            self.assertEqual((out[0].argmax(), out[7].argmax()), (0, 2))

    def test_hidden_picture(self):
        px = flat((0, 0, 0))
        px[44:46, 30:60] = 1                                       # subtitles
        self.assertTrue(core.picture_hidden(px))
        self.assertFalse(core.picture_hidden(flat((.03, .03, .03))))


class SettingsFile(unittest.TestCase):
    def setUp(self):
        self.path = os.path.join(tempfile.mkdtemp(), "settings.toml")

    def read(self):
        s = core.Settings(self.path)
        s.refresh()
        return s

    def test_round_trip(self):
        shipped = core.Settings()
        shipped.refresh()
        shipped.path = self.path
        shipped.data.setdefault("game", {})['odd "name"\\x.exe'] = {"effects": 2.5, "look_to": 0.7}
        app.write_settings(shipped)
        back = self.read()
        for kind in ("video", "games", "music", "idle"):
            self.assertEqual(shipped.get(kind), back.get(kind))
        for game in shipped.named_games():
            self.assertEqual(shipped.get("games", game), back.get("games", game))
        self.assertEqual(shipped.video_titles(), back.video_titles())

    def test_limits_and_mistakes(self):
        with open(self.path, "w") as f:
            f.write('[games]\nspeed = 999\nbrightness = "x"\n')
        s = self.read()
        self.assertEqual((s.get("games")["speed"], s.get("games")["brightness"]), (5, 1.0))
        with open(self.path, "w") as f:
            f.write("[games\n")
        s.next = s.stamp = 0
        s.refresh()
        self.assertEqual(s.get("games")["speed"], 5)


class FirstStart(unittest.TestCase):
    def test_new_user_gets_normal_settings(self):
        import tempfile
        import app
        path = os.path.join(tempfile.mkdtemp(), "settings.toml")
        app.first_settings(core.Settings(path))
        s = core.Settings(path)
        s.refresh()
        self.assertEqual((s.white(), s.wiz()["on"], s.wiz()["music"]), (False, False, False))
        self.assertEqual(s.get("games")["effects"], 1.0)
        self.assertEqual(s.get("games", "dota2.exe")["look_to"], 0.76)
        with open(path, "w") as f:
            f.write("[idle]\nbrightness = 0.1\n")
        app.first_settings(core.Settings(path))                    # never replaces an existing file
        with open(path) as f:
            self.assertEqual(f.read(), "[idle]\nbrightness = 0.1\n")


class WhiteLight(unittest.TestCase):
    def test_white_switches_everything_off(self):
        import argparse
        shown, asked, given = [], [], []
        class Loud:
            playing, bands, beats = True, np.ones(3), 5
        class Control:
            screen, sound = None, Loud()
            def leave(self): return False
            def seen(self, scene, app, game): self.scene = scene
            def colours(self, zones, scene, bands): given.append(scene)
        class Fake:
            def show(self, rgb): shown.append(rgb.copy())
        class Look:
            def __init__(self, monitor): asked.append(1)
        keep = core.SETTINGS, core.full_screen_app, core.Screen
        core.SETTINGS = core.Settings("missing.toml")
        core.SETTINGS.data = {"white": {"on": True, "brightness": 0.5}}
        core.full_screen_app, core.Screen = lambda: "game.exe", Look
        try:
            core.run(Fake(), argparse.Namespace(mode="auto", monitor=None, flip=False, brightness=1.0), 1.5, Control())
        finally:
            core.SETTINGS, core.full_screen_app, core.Screen = keep
        self.assertTrue(np.allclose(shown[-1], 0.5, atol=0.01))    # steady white, in spite of sound and a game
        self.assertTrue(np.allclose(shown[-1], shown[-8], atol=0.01))
        self.assertEqual((asked, set(given)), ([], {"white"}))      # the screen is not even looked at


class Background(unittest.TestCase):
    """The tray app's lights thread: pause, resume, CAM and quit."""
    def test_pause_cam_and_quit(self):
        class Fake:
            name, channels, count = "fake", [(0, 20)], 0
            def __init__(self): self.dev, self.shown, self.closed = Device(), [], False
            def connect(self): Fake.count += 1; Fake.now = self; return True
            def show(self, rgb): self.shown.append(rgb)
            def close(self): self.closed = True
        class Quiet:
            playing, bands, beats = False, np.zeros(3), 0
            def start(self): pass
        cam = [False]
        keep = app.cam_running, core.full_screen_app, core.video_window
        app.cam_running, core.full_screen_app, core.video_window = lambda: cam[0], lambda: "", lambda: None
        try:
            t = app.Lights(Fake)
            t.sound = Quiet()
            t.start()
            time.sleep(.6)
            self.assertGreater(len(Fake.now.shown), 5)
            self.assertEqual(t.status, "Nothing playing")
            t.paused = True
            time.sleep(.8)
            self.assertTrue(Fake.now.closed)
            t.paused = False
            time.sleep(.8)
            self.assertEqual(Fake.count, 2)
            cam[0], t._cam_at = True, 0
            time.sleep(.8)
            seen = len(Fake.now.shown)
            self.assertIn("NZXT CAM", t.status)
            self.assertFalse(Fake.now.closed)                      # no "lights off" sent over CAM
            time.sleep(.3)
            self.assertEqual(len(Fake.now.shown), seen)
            cam[0], t._cam_at = False, 0
            time.sleep(.8)
            self.assertEqual(Fake.count, 3)
            t.stopping = True
            t.join(3)
            self.assertFalse(t.is_alive())
            self.assertTrue(Fake.now.closed)
        finally:
            app.cam_running, core.full_screen_app, core.video_window = keep


if __name__ == "__main__":
    unittest.main()
