"""The colour picture's depth map, guessed by a neural network from that picture alone: UniDepthV2, its small version.

    surface = depth.Depth(matrix, size, upside_down)     matrix: K of the pictures it will get, size: their (width, height)
    metres = surface.ask(bgr)               (HEIGHT, WIDTH) 32-bit floats, a new array each time
    surface.close()

Trust the shape, not the distance: on 31 pictures of the calibration board (2026-12-29) the distances were 2.3 to 4.7
times too far and changed between pictures taken a second apart, but once scaled to the true distance the shape was
right within 1 to 3 mm. So align.py scales it to the Distance slider.

It expects pictures the right way up, so upside down ones are turned for it, and the depth map is turned back. On the
same 31 pictures, upside down, that brought its distances from 3.1 to 2.5 times too far.

The network runs in a program of its own, depth_server.py, on the Jetson's GPU. FOLDER holds what it needs, which is not
in this repo: venv (tensorrt-cu13, cuda-python) and unidepth.engine, made from the network on that computer. UniDepth is
CC BY-NC 4.0: not for commercial use.
"""
from pathlib import Path
import subprocess

import cv2
import numpy as np

FOLDER = Path.home() / ".local" / "share" / "path-depth"
PYTHON = FOLDER / "venv" / "bin" / "python"
ENGINE = FOLDER / "unidepth.engine"
SLOWEST = 0.25  # steadied(): the part of a small change that shows at once
AT_ONCE = 0.12  # A change this big, as part of the depth, shows fully at once: something moved
SERVER = Path(__file__).with_name("depth_server.py")
WIDTH, HEIGHT = 518, 392  # Of the pictures the network takes, as in depth_server.py


def unavailable():  # None if this computer can do it, otherwise the reason
    for needed in (PYTHON, ENGINE):
        if not needed.exists():
            return f"UniDepth is not installed: no {needed}"
    return None


def steadied(before, metres):
    """The next depth map to use: metres, blended with the map used before (None at the start) so that it does not shake
    on a still scene. Only the shape is kept, as parts of the middle depth. Tried 2026-12-29 on two photos given fresh
    sensor noise and lamp flicker: the jumps from one map to the next became 3.6 and 6 times smaller."""
    shape = metres / np.median(metres)
    if before is None:
        return shape
    change = cv2.blur(np.abs(shape - before) / before, (15, 15))  # Around each pixel, so that single ones do not stand out
    return before + np.clip(change / AT_ONCE, SLOWEST, 1) * (shape - before)


class Depth:
    def __init__(self, matrix, size, upside_down=False):
        self.upside_down = upside_down
        across, down = WIDTH / size[0], HEIGHT / size[1]
        middle = matrix[0, 2] + 0.5, matrix[1, 2] + 0.5  # In depth_server.py a pixel's corner is at 0, its middle at 0.5
        if upside_down:
            middle = size[0] - middle[0], size[1] - middle[1]
        numbers = matrix[0, 0] * across, matrix[1, 1] * down, middle[0] * across, middle[1] * down
        self.server = subprocess.Popen([PYTHON, SERVER, ENGINE, *map(str, numbers)], stdin=subprocess.PIPE, stdout=subprocess.PIPE)

    def ask(self, bgr):  # Waits for the answer. Raises RuntimeError if the server is gone
        small = cv2.resize(bgr, (WIDTH, HEIGHT), interpolation=cv2.INTER_AREA)
        if self.upside_down:
            small = cv2.rotate(small, cv2.ROTATE_180)
        try:
            self.server.stdin.write(small.tobytes())
            self.server.stdin.flush()
        except BrokenPipeError:
            pass  # The empty answer below says it
        answer = self.server.stdout.read(WIDTH * HEIGHT * 4)
        if len(answer) < WIDTH * HEIGHT * 4:
            raise RuntimeError(f"UniDepth's program ended (exit status {self.server.wait()})")
        metres = np.frombuffer(answer, np.float32).reshape(HEIGHT, WIDTH)
        return cv2.rotate(metres, cv2.ROTATE_180) if self.upside_down else metres

    def close(self):
        self.server.stdin.close()
        self.server.stdout.close()
        self.server.wait()
