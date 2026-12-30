"""The aligned view's picture: the FL camera's live picture laid over the colour camera's, moved by sliders.
camera_ui.py's "Aligned view" window has the sliders and shows what overlay() returns. Only a view: nothing here
reaches what Capture and Record save, and the slider values are not kept between runs.

With a calibration (calibrate.py makes the file, load() reads it) the FL picture is put where the two cameras'
geometry says it belongs, for things on a plane that faces the FL camera at the Distance slider's value:

    X_color = R X_fl + t,  plane n^T X_fl = d   ->   H = K_color (R + t n^T / d) K_fl^-1

H is for pictures without lens distortion, so placing() first takes each colour pixel's distortion out, goes back
through H, and puts the FL lens's distortion in: one cv2.remap() of the FL picture, the colour picture untouched.
The pictures here are the reduced previews, so both camera matrices are first converted to them (preview_matrix()).
d is measured from the FL camera's centre of projection, which lies inside the lens, not from its front. Things
nearer or farther than d are drawn shifted. The other six sliders then fine-tune, about the picture's centre.

Without a calibration, or when a camera's size is not the one calibrated (unusable()), only the six sliders place
the FL picture: it is first fitted to the colour picture's size (stretched if their shapes differ), then scaled, turned
in 3D about its centre (roll in the picture's plane, pitch and yaw tilting it away from the viewer, drawn as a camera
1.5 picture widths away would see it) and shifted. The two cameras are not synchronised: the overlay pairs each
camera's newest picture, which can be a frame apart.
"""
import json
import math
from pathlib import Path

import cv2
import numpy as np

from cameras import CAMERAS, imx412, tevs

SLIDERS = {  # By name: label, lowest, highest, step, value at start. The order the window shows them
    "distance": ("Distance mm", 150, 1000, 1, 450),  # Of the plane from the FL camera. Only used with a calibration
    "x": ("X offset %", -40, 40, 0.1, 0),  # Of the picture's width, to the right
    "y": ("Y offset %", -40, 40, 0.1, 0),  # Of its height, down
    "roll": ("Roll °", -180, 180, 0.1, 0),  # Clockwise
    "pitch": ("Pitch °", -30, 30, 0.1, 0),  # About the horizontal axis
    "yaw": ("Yaw °", -30, 30, 0.1, 0),  # About the vertical axis
    "scale": ("Scale", 0.2, 5, 0.01, 1),
}
OPACITY = 0.5  # Of the FL picture where it lies over the colour one
FOCAL = 1.5  # Distance of the imagined camera that pitch and yaw are drawn for, in picture widths (or heights, if taller)
CALIBRATION = Path.home() / "Desktop" / "PATH-captures" / "calibration.json"  # calibrate.py writes it, camera_ui.py reads it
NORMAL = (0, 0, 1)  # n: the direction the plane faces, in the FL camera's frame. Straight at the FL camera

SEARCH = ((4, 6), (2, 3))  # find_distance(): how many times smaller the colour and the FL preview are made, first round, second round
LEAST_OVERLAP = 0.2  # Of the colour picture: a distance that leaves less of it under the FL picture scores nothing
MATCHED = 0.04  # How far the best distance must score above those near it: a match is a sharp peak, a glow only a broad hump. Measured 2026-12-29: 20 matching scenes 0.051 and up, 222 glows, noise and wrong scenes 0.026 and down

_placed = {}  # What placing() made last and what it made it for: the maps are only made again when that changes


def load(path=CALIBRATION):
    """The calibration calibrate.py saved, or None if there is no such file. By camera name ("fl", "color"): "size"
    (width, height) of the full frames it was made from, "matrix" K for them, "distortion" (k1, k2, p1, p2, k3).
    "R" and "t" (mm): X_color = R X_fl + t. "error": its reprojection error in pixels. Raises ValueError or KeyError
    for a file that is not one."""
    path = Path(path)
    if not path.exists():
        return None
    saved = json.loads(path.read_text())
    calibration = {"file": path.name, "error": float(saved["error_px"]),
                   "R": np.array(saved["R"], float).reshape(3, 3), "t": np.array(saved["t_mm"], float).reshape(3)}
    for name in (tevs.NAME, imx412.NAME):
        width, height = saved[name]["size"]
        calibration[name] = {"size": (width, height), "matrix": np.array(saved[name]["matrix"], float).reshape(3, 3),
                             "distortion": np.array(saved[name]["distortion"], float).reshape(5)}
    return calibration


def unusable(calibration, sizes):
    """Why the calibration cannot place pictures from frames of these sizes ({camera name: (width, height)}), or None
    if it can. Only the sizes it was made at are taken: a smaller colour size is a centre crop, which moves the image
    centre, and nobody has checked whether a smaller FL size is a crop or the whole sensor scaled down."""
    for name in (tevs.NAME, imx412.NAME):
        made_width, made_height = calibration[name]["size"]
        if sizes[name] != (made_width, made_height):
            width, height = sizes[name]
            return f"{CAMERAS[name].SENSOR} is {width} x {height}, the calibration is for {made_width} x {made_height}"
    return None


def plane(calibration, distance):
    """R + t n^T / d: takes a point seen by the FL camera to where the colour camera sees it, if it lies on the plane
    at that distance (mm). Both in units of the focal length, without lens distortion: the K matrices come around it."""
    return calibration["R"] + np.outer(calibration["t"], NORMAL) / distance


def homography(calibration, distance):
    """H for full frames: takes a pixel of the FL frame to its pixel in the colour frame, both without lens distortion."""
    return calibration[imx412.NAME]["matrix"] @ plane(calibration, distance) @ np.linalg.inv(calibration[tevs.NAME]["matrix"])


def preview_matrix(matrix, pixel):
    """A full frame's camera matrix K, converted to that camera's preview. pixel: what the camera's preview_pixel()
    returns, (frame pixels from one preview pixel to the next, where the first one's centre lies in the frame)."""
    spacing, first = pixel
    return np.array([[1 / spacing, 0, -first / spacing], [0, 1 / spacing, -first / spacing], [0, 0, 1]]) @ matrix


def distort(x, y, distortion):
    """Where a lens draws the point that would be at (x, y) without its distortion, in units of the focal length.
    OpenCV's model with the five coefficients k1, k2, p1, p2, k3."""
    k1, k2, p1, p2, k3 = distortion
    r2 = x * x + y * y
    radial = 1 + r2 * (k1 + r2 * (k2 + r2 * k3))
    return (x * radial + 2 * p1 * x * y + p2 * (r2 + 2 * x * x),
            y * radial + p1 * (r2 + 2 * y * y) + 2 * p2 * x * y)


def placing(calibration, pixels, size, fl_size, values):
    """The two cv2.remap() maps that put the FL preview where it belongs in the colour preview: for every pixel of
    the colour preview, the x and the y of the FL preview's point that shows the same spot of the plane.
    pixels: by camera name, its preview_pixel(). size, fl_size: (width, height) of the colour and the FL preview."""
    made_for = (pixels, size, fl_size, values)
    if _placed.get("calibration") is calibration and _placed["made_for"] == made_for:
        return _placed["maps"]
    colour = calibration[imx412.NAME]
    colour_matrix = preview_matrix(colour["matrix"], pixels[imx412.NAME])
    grid_for = (pixels[imx412.NAME], size)
    if _placed.get("calibration") is not calibration or _placed["grid_for"] != grid_for:
        width, height = size  # Every pixel of the colour preview with its lens distortion taken out. The slow part, kept
        across, down = np.meshgrid(np.arange(width, dtype=np.float64), np.arange(height, dtype=np.float64))
        points = np.stack([across.ravel(), down.ravel()], axis=1).reshape(-1, 1, 2)
        straight = cv2.undistortPoints(points, colour_matrix, colour["distortion"], P=colour_matrix).reshape(-1, 2)
        _placed["grid"] = np.vstack([straight.T, np.ones(len(straight))])  # 3 rows: x, y, 1
        _placed["grid_for"] = grid_for
    fine = matrix(size, size, values)  # The six sliders, in the colour preview. At their start values it changes nothing
    back = np.linalg.inv(fine @ colour_matrix @ plane(calibration, values["distance"]))
    x, y, depth = back @ _placed["grid"]
    behind = depth <= 0  # The sliders can tilt part of the picture behind the viewer: nothing is drawn there
    depth[behind] = 1
    x, y = distort(x / depth, y / depth, calibration[tevs.NAME]["distortion"])
    fl_matrix = preview_matrix(calibration[tevs.NAME]["matrix"], pixels[tevs.NAME])
    map_x = fl_matrix[0, 0] * x + fl_matrix[0, 1] * y + fl_matrix[0, 2]
    map_y = fl_matrix[1, 1] * y + fl_matrix[1, 2]
    map_x[behind] = -1  # Outside the FL picture
    shape = (size[1], size[0])
    maps = (map_x.reshape(shape).astype(np.float32), map_y.reshape(shape).astype(np.float32))
    _placed.update(calibration=calibration, made_for=(dict(pixels), size, fl_size, dict(values)), maps=maps)
    return maps


def matrix(fl_size, size, values):
    """The 3x3 matrix that takes a point of the FL picture to its place in the colour picture.
    fl_size, size: (width, height) of the FL and the colour picture. values: by slider name, see SLIDERS."""
    fl_width, fl_height = fl_size
    width, height = size
    half_width = width / 2 * values["scale"]
    half_height = height / 2 * values["scale"]
    corners = [(-half_width, -half_height), (half_width, -half_height), (half_width, half_height), (-half_width, half_height)]

    pitch = math.radians(values["pitch"])
    yaw = math.radians(values["yaw"])
    roll = math.radians(values["roll"])
    about_x = np.array([[1, 0, 0], [0, math.cos(pitch), -math.sin(pitch)], [0, math.sin(pitch), math.cos(pitch)]])
    about_y = np.array([[math.cos(yaw), 0, math.sin(yaw)], [0, 1, 0], [-math.sin(yaw), 0, math.cos(yaw)]])
    about_z = np.array([[math.cos(roll), -math.sin(roll), 0], [math.sin(roll), math.cos(roll), 0], [0, 0, 1]])
    turn = about_z @ about_y @ about_x

    focal = max(width, height) * FOCAL
    centre_x = width / 2 + values["x"] / 100 * width
    centre_y = height / 2 + values["y"] / 100 * height
    placed = []
    for corner_x, corner_y in corners:
        x, y, z = turn @ np.array([corner_x, corner_y, 0])
        depth = max(z + focal, 1e-3)  # Never behind the imagined camera
        placed.append((focal * x / depth + centre_x, focal * y / depth + centre_y))
    fl_corners = [(0, 0), (fl_width, 0), (fl_width, fl_height), (0, fl_height)]  # The same order: clockwise from the top left
    return cv2.getPerspectiveTransform(np.float32(fl_corners), np.float32(placed))


def overlay(colour, fl, values, calibration=None, pixels=None):
    """The colour picture (8-bit BGR) with the FL picture (16-bit grey) laid over it as grey, half see-through, where
    the sliders put it. Returns a new 8-bit BGR picture of the colour picture's size. With a calibration (load()'s,
    and pixels: by camera name, its preview_pixel()) the pictures must be the two cameras' previews, see placing()."""
    height, width = colour.shape[:2]
    fl_height, fl_width = fl.shape
    marked = np.empty((fl_height, fl_width, 2), np.uint8)
    marked[:, :, 0] = fl >> 8  # 8-bit grey
    marked[:, :, 1] = 255  # A second plane, all 255: after the move it says where the FL picture is
    if calibration is None:
        moved = cv2.warpPerspective(marked, matrix((fl_width, fl_height), (width, height), values), (width, height))
    else:
        map_x, map_y = placing(calibration, pixels, (width, height), (fl_width, fl_height), values)
        moved = cv2.remap(marked, map_x, map_y, cv2.INTER_LINEAR)
    grey, covered = cv2.split(moved)
    blended = cv2.addWeighted(colour, 1 - OPACITY, cv2.cvtColor(grey, cv2.COLOR_GRAY2BGR), OPACITY, 0)
    shown = colour.copy()
    cv2.copyTo(blended, cv2.compare(covered, 127, cv2.CMP_GT), shown)  # Only where the FL picture is
    return shown


def shrunk(picture, camera, pixel, times):
    """A preview at 1 / times its size (8-bit grey) with the lens distortion taken out, and its camera matrix."""
    height, width = picture.shape
    small = cv2.resize(picture[:height // times * times, :width // times * times], None, fx=1 / times, fy=1 / times, interpolation=cv2.INTER_AREA)
    spacing, first = pixel
    small_matrix = preview_matrix(camera["matrix"], (spacing * times, first + spacing * (times - 1) / 2))
    return cv2.undistort(small, small_matrix, camera["distortion"]), small_matrix


def likeness(colour, moved):
    """How well two 8-bit grey pictures match: their normalized mutual information, 1 = not at all, 2 = perfectly. It
    asks how well one picture's grey tells the other's, so it does not matter that the cameras see different light.
    Greys below 8 in moved mean outside the FL picture and are left out."""
    counts = np.bincount((colour.ravel() >> 3).astype(np.intp) * 32 + (moved.ravel() >> 3), minlength=1024).reshape(32, 32)[:, 1:]
    total = counts.sum()
    if total < colour.size * LEAST_OVERLAP:
        return 1.0
    share = counts / total

    def entropy(p):
        p = p[p > 0]
        return -(p * np.log(p)).sum()

    both = entropy(share)
    return (entropy(share.sum(axis=0)) + entropy(share.sum(axis=1))) / both if both > 0 else 1.0


def find_distance(colour, fl, calibration, pixels):
    """The distance of the plane (mm, as the Distance slider) at which the FL preview matches the colour preview best,
    or None if no distance stands out (MATCHED). It tries every distance of the slider's range on small pictures, then
    the best one's surroundings on bigger ones. It needs an FL picture that shows the scene, so light the FL camera can
    see: with the emission filter and only a glow on black there is nothing to match, and it returns None. A stand-in
    until something measures the distance: whatever does only has to set the Distance slider."""
    lowest, highest = SLIDERS["distance"][1:3]
    offset = np.hypot(*calibration["t"][:2])  # Sideways, mm: what makes the pictures shift with the distance
    grey = cv2.cvtColor(colour, cv2.COLOR_BGR2GRAY)
    fl_grey = cv2.convertScaleAbs(fl, alpha=247 / 65535, beta=8)  # 8 to 255: 0 is left for outside the picture
    distance = None
    for times, fl_times in SEARCH:
        small, matrix_colour = shrunk(grey, calibration[imx412.NAME], pixels[imx412.NAME], times)
        fl_small, matrix_fl = shrunk(fl_grey, calibration[tevs.NAME], pixels[tevs.NAME], fl_times)
        step = 1 / (offset * matrix_colour[0, 0])  # In 1 / distance: moves the FL picture by one pixel
        if distance is None:
            tried = np.arange(1 / highest, 1 / lowest, step)
        else:
            tried = 1 / distance + np.arange(-4, 4.1, 0.5) * step
        scores = []
        for inverse in tried:
            h = matrix_colour @ plane(calibration, 1 / inverse) @ np.linalg.inv(matrix_fl)
            scores.append(likeness(small, cv2.warpPerspective(fl_small, h, small.shape[::-1])))
        scores = np.array(scores)
        best = int(np.argmax(scores))
        steps_away = np.abs(np.arange(len(scores)) - best)
        if distance is None and scores[best] - scores[(steps_away >= 3) & (steps_away <= 8)].mean() < MATCHED:
            return None
        distance = 1 / tried[best]
    if 0 < best < len(scores) - 1:  # Between the tried ones: the top of the parabola through the best three
        left, middle, right = scores[best - 1:best + 2]
        bend = left - 2 * middle + right
        if bend < 0:
            distance = 1 / (tried[best] + 0.5 * (left - right) / bend * (tried[1] - tried[0]))
    return float(np.clip(distance, lowest, highest))
