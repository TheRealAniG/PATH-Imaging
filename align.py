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

SHOWN_DEPTHS = (0.7, 1.3)  # depth_picture(): the nearest and the farthest depth with a colour of their own, times the middle one
COARSE = 4  # draping(): preview pixels from one worked-out point to the next
SEARCH = ((4, 6), (2, 3))  # find_distance(): how many times smaller the colour and the FL preview are made, first round, second round
LEAST_OVERLAP = 0.2  # Of the colour picture: a distance that leaves less of it under the FL picture scores nothing
TWIST_RANGE = (6, 14)  # find_twist(): degrees each way, up and down, and around
MATCHED = 0.04  # How far the best distance must score above those near it: a match is a sharp peak, a glow only a broad hump. Measured 2026-12-29, without the FL camera's 825/22 filter: 20 matching scenes 0.051 and up, 222 glows, noise and wrong scenes 0.026 and down

_placed = {}  # What placing() made last and what it made it for: the maps are only made again when that changes
_draped = {}  # The same for draping()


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


def draped(rays, depth, calibration, distance):
    """Where the FL camera sees the points of a surface: (count, 3), mm in its frame. rays: (count, 3), the directions the
    colour camera sees them in, z = 1. depth: (count,), their depths from the colour camera, of which only the shape
    counts: they are scaled so that the middle depth of the points becomes distance (mm, from the FL camera)."""
    turn, offset = calibration["R"], calibration["t"]
    points = (rays * depth[:, None]) @ turn  # X_fl = R^T (X_color - t), with X_color = scale * depth * ray
    shift = offset @ turn
    scale = (distance + shift[2]) / np.median(points[:, 2])
    return points * scale - shift


def draping(calibration, pixels, size, values, depth):
    """Like placing(), for a surface that is not a plane: depth is the colour picture's depth map, of any size, see
    draped(). The maps are worked out for every COARSE-th pixel and filled in between, since the depth is smooth."""
    made_for = (pixels, size, values)
    if _draped.get("depth") is depth and _draped["calibration"] is calibration and _draped["made_for"] == made_for:
        return _draped["maps"]
    width, height = size
    columns, rows = width // COARSE, height // COARSE
    across, down = np.meshgrid((np.arange(columns) + 0.5) * width / columns - 0.5, (np.arange(rows) + 0.5) * height / rows - 0.5)
    spots = np.column_stack([across.ravel(), down.ravel()])
    colour = calibration[imx412.NAME]
    flat = cv2.undistortPoints(spots.reshape(-1, 1, 2), preview_matrix(colour["matrix"], pixels[imx412.NAME]), colour["distortion"]).reshape(-1, 2)
    rays = np.column_stack([flat, np.ones(len(flat))])
    small = cv2.resize(depth, (columns, rows), interpolation=cv2.INTER_AREA).ravel()
    x, y, z = draped(rays, small, calibration, values["distance"]).T
    z = np.maximum(z, 1)
    x, y = distort(x / z, y / z, calibration[tevs.NAME]["distortion"])
    fl_matrix = preview_matrix(calibration[tevs.NAME]["matrix"], pixels[tevs.NAME])
    map_x = (fl_matrix[0, 0] * x + fl_matrix[0, 2]).reshape(rows, columns).astype(np.float32)
    map_y = (fl_matrix[1, 1] * y + fl_matrix[1, 2]).reshape(rows, columns).astype(np.float32)
    fine = matrix(size, size, values)  # The six other sliders move the finished maps. Outside them: -1, outside the FL picture
    maps = tuple(cv2.warpPerspective(cv2.resize(each, size, interpolation=cv2.INTER_LINEAR), fine, size, borderValue=-1) for each in (map_x, map_y))
    _draped.update(depth=depth, calibration=calibration, made_for=(dict(pixels), size, dict(values)), maps=maps)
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


def overlay(colour, fl, values, calibration=None, pixels=None, depth=None):
    """The colour picture (8-bit BGR) with the FL picture (16-bit grey) laid over it as grey, half see-through, where
    the sliders put it. Returns a new 8-bit BGR picture of the colour picture's size. With a calibration (load()'s,
    and pixels: by camera name, its preview_pixel()) the pictures must be the two cameras' previews, see placing().
    With depth (depth.py's map of the colour picture) the FL picture follows that shape instead of a plane."""
    height, width = colour.shape[:2]
    fl_height, fl_width = fl.shape
    marked = np.empty((fl_height, fl_width, 2), np.uint8)
    marked[:, :, 0] = fl >> 8  # 8-bit grey
    marked[:, :, 1] = 255  # A second plane, all 255: after the move it says where the FL picture is
    if calibration is None:
        moved = cv2.warpPerspective(marked, matrix((fl_width, fl_height), (width, height), values), (width, height))
    else:
        if depth is None:
            map_x, map_y = placing(calibration, pixels, (width, height), (fl_width, fl_height), values)
        else:
            map_x, map_y = draping(calibration, pixels, (width, height), values, depth)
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


def find_distance(colour, fl, calibration, pixels, depth=None):
    """The distance of the plane (mm, as the Distance slider) at which the FL preview matches the colour preview best,
    or None if no distance stands out (MATCHED). It tries every distance of the slider's range on small pictures, then
    the best one's surroundings on bigger ones. It needs an FL picture that shows the scene, so light the FL camera can
    see: with the emission filter and only a glow on black there is nothing to match, and it returns None. A stand-in
    until something measures the distance: whatever does only has to set the Distance slider.
    With depth it tries the distances of that shape's middle instead of a plane's."""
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
        if depth is not None:
            rows, columns = small.shape
            across, down = np.meshgrid(np.arange(columns), np.arange(rows))
            rays = np.stack([across.ravel(), down.ravel(), np.ones(small.size)]).T @ np.linalg.inv(matrix_colour).T
            shape = cv2.resize(depth, (columns, rows), interpolation=cv2.INTER_AREA).ravel()
        scores = []
        for inverse in tried:
            if depth is None:
                h = matrix_colour @ plane(calibration, 1 / inverse) @ np.linalg.inv(matrix_fl)
                moved = cv2.warpPerspective(fl_small, h, small.shape[::-1])
            else:
                x, y, z = draped(rays, shape, calibration, 1 / inverse).T
                z = np.maximum(z, 1)
                map_x = (matrix_fl[0, 0] * x / z + matrix_fl[0, 2]).reshape(rows, columns).astype(np.float32)
                map_y = (matrix_fl[1, 1] * y / z + matrix_fl[1, 2]).reshape(rows, columns).astype(np.float32)
                moved = cv2.remap(fl_small, map_x, map_y, cv2.INTER_LINEAR)
            scores.append(likeness(small, moved))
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


def twisted(calibration, twist):
    """The calibration after the FL camera has turned in its mount by twist: degrees about its x axis (up and down) and
    about the direction it looks in."""
    up, around = np.radians(twist)
    turn = cv2.Rodrigues(np.array([up, 0, around], float))[0]
    return {**calibration, "R": calibration["R"] @ turn}


def find_twist(colour, fl, calibration, pixels):
    """How far the FL camera has turned in its mount since the calibration, worked out like find_distance() from the two
    pictures alone: (twist, distance), twist as twisted() takes it, or None if nothing matches clearly. A turn to the
    side is not looked for: it moves the picture like another distance does. It ends up in distance, which then is a
    little wrong as a number while the pictures still lie on each other. Tried 2026-12-29 on a rig that had turned by 8.5
    degrees: from 26 mm apart to 0.3 to 0.4 mm."""
    grey = cv2.cvtColor(colour, cv2.COLOR_BGR2GRAY)
    fl_grey = cv2.convertScaleAbs(fl, alpha=247 / 65535, beta=8)
    offset = np.hypot(*calibration["t"][:2])
    found, best = None, 0
    for times, fl_times in ((8, 12), (4, 6), (2, 3)):
        small, matrix_colour = shrunk(grey, calibration[imx412.NAME], pixels[imx412.NAME], times)
        fl_small, matrix_fl = shrunk(fl_grey, calibration[tevs.NAME], pixels[tevs.NAME], fl_times)
        back = np.linalg.inv(matrix_fl)

        def score(up, around, inverse):
            h = matrix_colour @ plane(twisted(calibration, (up, around)), 1 / inverse) @ back
            return likeness(small, cv2.warpPerspective(fl_small, h, small.shape[::-1]))

        pixel = 1 / (offset * matrix_colour[0, 0])  # In 1 / distance: moves the FL picture by one pixel
        degree = np.degrees(1 / matrix_colour[0, 0])  # The same as a turn up or down
        if found is None:  # Everything within TWIST_RANGE, in steps of about two pixels
            for around in np.arange(-TWIST_RANGE[1], TWIST_RANGE[1] + 0.1, 2):
                for up in np.arange(-TWIST_RANGE[0], TWIST_RANGE[0] + 0.1, 1.5):
                    for inverse in np.arange(1 / 700, 1 / 220, 2 * pixel):
                        value = score(up, around, inverse)
                        if value > best:
                            found, best = [up, around, inverse], value
            if found is None:
                return None
        else:
            best = score(*found)
        steps = [degree, 1.0 if times == 8 else 0.4, pixel]
        for _ in range(7):  # Uphill, one number after the other, in ever smaller steps
            for which in (2, 1, 0):
                for sign in (1, -1):
                    while True:
                        tried = list(found)
                        tried[which] += sign * steps[which]
                        value = score(*tried)
                        if value <= best or not 1 / 1000 < tried[2] < 1 / 150:
                            break
                        found, best = tried, value
            steps = [step * 0.6 for step in steps]
    twist = (found[0], found[1])
    distance = find_distance(colour, fl, twisted(calibration, twist), pixels)  # Must find the same by itself: a chance match does not
    if distance is None or abs(distance * found[2] - 1) > 0.03 or abs(found[1]) > TWIST_RANGE[1] + 1 or abs(found[0]) > TWIST_RANGE[0] + 1:
        return None
    return twist, distance


def upside_down(values):
    """The slider values for a picture that is shown turned by 180 degrees, so that right stays right and down stays down."""
    return {**values, **{name: -values[name] for name in ("x", "y", "pitch", "yaw")}}


def depth_picture(colour, depth, distance):
    """The colour picture beside its depth map: red is near, blue is far, on a fixed scale around distance (mm), which
    the middle depth is scaled to as in draped(). The numbers are only right if distance is."""
    height, width = colour.shape[:2]
    near, far = SHOWN_DEPTHS
    ratio = cv2.resize(depth, (width, height), interpolation=cv2.INTER_LINEAR) / np.median(depth)
    shade = np.clip((far - ratio) / (far - near), 0, 1)  # 1 near, 0 far
    shade[-24:] = np.linspace(1, 0, width)  # The scale, along the bottom
    shown = cv2.applyColorMap((shade * 255).astype(np.uint8), cv2.COLORMAP_TURBO)
    for share, text in ((0.01, near), (0.44, (near + far) / 2), (0.86, far)):
        place = (round(share * width), height - 7)
        cv2.putText(shown, f"{text * distance:.0f} mm", place, cv2.FONT_HERSHEY_SIMPLEX, 0.55, (0, 0, 0), 3, cv2.LINE_AA)
        cv2.putText(shown, f"{text * distance:.0f} mm", place, cv2.FONT_HERSHEY_SIMPLEX, 0.55, (255, 255, 255), 1, cv2.LINE_AA)
    return np.hstack([colour, shown])
