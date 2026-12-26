"""WiZ bulbs, tested with a pretend bulb on this PC. No network or hardware needed."""
import json
import os
import socket
import sys
import tempfile
import threading
import time
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import numpy as np
import wiz

WARM = {"mac": "aabbccddeeff", "state": True, "sceneId": 11, "temp": 2700, "dimming": 100}
RED = np.tile([1.0, 0, 0], (8, 1))


class PretendBulb(threading.Thread):
    def __init__(self):
        super().__init__(daemon=True)
        self.now, self.got, self.alive = dict(WARM), [], True
        self.lose = 0                                 # how many commands get lost on the way
        self.sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        self.sock.bind(("127.0.0.1", 0))
        self.sock.settimeout(0.1)
        self.address = self.sock.getsockname()

    def run(self):
        while self.alive:
            try:
                data, who = self.sock.recvfrom(4096)
            except OSError:
                continue
            msg = json.loads(data)
            if msg["method"] == "getPilot":
                self.sock.sendto(json.dumps({"method": "getPilot", "result": self.now}).encode(), who)
            elif self.lose:
                self.lose -= 1
            else:
                self.got.append((time.time(), msg["params"]))
                self.now = {"mac": WARM["mac"], "state": True, "sceneId": 0, **msg["params"]}
                self.sock.sendto(b'{"method":"setPilot","result":{"success":true}}', who)


class WizTest(unittest.TestCase):
    def setUp(self):
        self.bulb = PretendBulb()
        self.bulb.start()
        self.use = {"on": True, "music": False, "brightness": 1.0, "pulse": 0.0}
        self.keep = os.path.join(tempfile.mkdtemp(), "wiz_state.json")
        self.wiz = self.make()

    def make(self):
        w = wiz.Wiz(lambda: self.use, self.keep, [self.bulb.address])
        w.start()
        return w

    def tearDown(self):
        self.wiz.stopping = True
        self.wiz.join(3)
        self.bulb.alive = False
        self.bulb.join(1)
        self.bulb.sock.close()

    def play(self, seconds, scene="screen", zones=RED):
        end = time.time() + seconds
        while time.time() < end:
            self.wiz.follow(zones, scene)
            time.sleep(0.04)

    def test_follow_and_put_back(self):
        self.play(1.5)
        self.assertEqual((self.bulb.now["r"], self.bulb.now["g"], self.bulb.now["dimming"]), (255, 1, 100))
        self.assertTrue(os.path.exists(self.keep))
        self.play(0.6, "idle")
        self.assertEqual((self.bulb.now["sceneId"], self.bulb.now["dimming"]), (11, 100))
        self.assertFalse(os.path.exists(self.keep))
        count = len(self.bulb.got)
        self.play(0.6, "music")                       # music is off, so the bulb is left alone
        self.assertEqual(len(self.bulb.got), count)

    def test_not_too_many_messages(self):
        end = time.time() + 2.5
        while time.time() < end:
            self.wiz.follow(np.random.rand(8, 3), "screen")
            time.sleep(0.02)
        gaps = np.diff([t for t, _ in self.bulb.got])
        self.assertGreater(len(gaps), 10)
        self.assertLess(len(self.bulb.got) / 2.5, 11)

    def test_lost_messages_do_not_lose_the_normal_setting(self):
        self.play(1.0)
        self.assertEqual(self.bulb.now["r"], 255)
        self.bulb.lose = 5
        self.play(1.3, "idle")
        self.play(1.0)                                # the next video starts
        with open(self.keep) as f:
            self.assertEqual(json.load(f)[WARM["mac"]]["sceneId"], 11)
        self.bulb.lose = 5
        self.play(3.0, "white")
        self.assertEqual(self.bulb.now["sceneId"], 11)
        self.assertFalse(os.path.exists(self.keep))

    def test_quit_with_lost_messages(self):
        self.play(1.0)
        self.bulb.lose = 3
        self.wiz.stopping = True
        self.wiz.join(3)
        self.assertEqual(self.bulb.now["sceneId"], 11)

    def test_off_stays_off(self):
        self.bulb.now["state"] = False
        self.play(1.2)
        self.assertEqual(self.bulb.got, [])

    def test_switched_off_during_a_video(self):
        stayed = 0
        for _ in range(5):
            self.bulb.now = dict(WARM)
            time.sleep(0.1)
            self.wiz.find_at = 0
            self.play(1.0, zones=np.random.rand(8, 3))
            for b in self.wiz.bulbs.values():
                b.ask_at = 0
            self.bulb.now["state"] = False
            self.play(0.5, zones=np.random.rand(8, 3))
            stayed += not self.bulb.now["state"]
        self.assertGreaterEqual(stayed, 4)

    def test_quit_and_stale_put_back(self):
        self.play(1.0)
        time.sleep(2.0)                               # paused: the lights stop giving colours
        self.assertEqual(self.bulb.now["sceneId"], 11)
        self.play(0.8)
        self.assertEqual(self.bulb.now["r"], 255)
        self.wiz.stopping = True
        self.wiz.join(3)
        time.sleep(0.2)
        self.assertEqual(self.bulb.now["sceneId"], 11)

    def test_put_back_after_a_sudden_stop(self):
        self.wiz.stopping = True
        self.wiz.join(3)
        with open(self.keep, "w") as f:
            json.dump({WARM["mac"]: WARM}, f)
        self.bulb.now = {"mac": WARM["mac"], "state": True, "sceneId": 0, "r": 255, "g": 1, "b": 1, "dimming": 50}
        self.use["on"] = False
        self.wiz = self.make()
        time.sleep(1)
        self.assertEqual(self.bulb.now["sceneId"], 11)

    def test_beats_show(self):
        zones = np.tile([0.5, 0.1, 0], (8, 1))
        for scene, low, high in (("music", 30, 95), ("screen", 45, 85)):
            for base, kick in ((0.1, 0.9), (0.5, 0.8)):         # clear and heavily squashed music
                beat, seen = wiz.Beat(), []
                for i in range(200):                            # two beats a second
                    level = beat.hear((kick if i % 12 < 2 else base, base / 2, 0), 100 + i * 0.04)
                    seen.append(wiz.colour_command(wiz.with_beat(zones, scene, level, 1.0))["dimming"])
                self.assertLess(min(seen[100:]), low, (scene, base))
                self.assertGreaterEqual(max(seen[100:]), high, (scene, base))
        still = wiz.colour_command(wiz.with_beat(zones, "screen", 0.0, 0.0))["dimming"]
        self.assertEqual(still, 50)                             # pulse 0 leaves the picture alone

    def test_fast_music_does_not_strobe(self):
        beat, seen = wiz.Beat(), []
        for i in range(200):
            seen.append(beat.hear((0.9 if i % 4 < 2 else 0.1, 0, 0), 100 + i * 0.04))   # 6 a second
        self.assertLess(max(seen[100:]) - min(seen[100:]), 0.5)

    def test_colours(self):
        self.assertEqual(wiz.colour_command((0, 0, 0)), {"r": 1, "g": 1, "b": 1, "dimming": 10})
        self.assertEqual(wiz.colour_command((0, 0, 1), 0.5)["dimming"], 50)
        self.assertEqual(wiz.restore_command({"state": True, "sceneId": 0, "temp": 4000, "dimming": 60}), {"temp": 4000, "dimming": 60})


if __name__ == "__main__":
    unittest.main()
