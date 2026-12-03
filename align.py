"""The aligned view's picture: the FL camera's live picture laid over the colour camera's, moved by six sliders.
camera_ui.py's "Aligned view" window has the sliders and shows what overlay() returns. Only a view: nothing here
reaches what Capture and Record save, and the slider values are not kept between runs.

The FL picture is first fitted to the colour picture's size (stretched if their shapes differ), then scaled, turned
in 3D about its centre (roll in the picture's plane, pitch and yaw tilting it away from the viewer, drawn as a camera
1.5 picture widths away would see it) and shifted. The two cameras are not synchronised: the overlay pairs each
camera's newest picture, which can be a frame apart.
"""
import math

import cv2
import numpy as np

SLIDERS = {  # By name: label, lowest, highest, step, value at start. The order the window shows them
    "x": ("X offset %", -40, 40, 0.1, 0),  # Of the picture's width, to the right
    "y": ("Y offset %", -40, 40, 0.1, 0),  # Of its height, down
    "roll": ("Roll °", -180, 180, 0.1, 0),  # Clockwise
    "pitch": ("Pitch °", -30, 30, 0.1, 0),  # About the horizontal axis
    "yaw": ("Yaw °", -30, 30, 0.1, 0),  # About the vertical axis
    "scale": ("Scale", 0.2, 5, 0.01, 1),
}
OPACITY = 0.5  # Of the FL picture where it lies over the colour one
FOCAL = 1.5  # Distance of the imagined camera that pitch and yaw are drawn for, in picture widths (or heights, if taller)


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


def overlay(colour, fl, values):
    """The colour picture (8-bit BGR) with the FL picture (16-bit grey) laid over it as grey, half see-through, where
    the sliders put it. Returns a new 8-bit BGR picture of the colour picture's size."""
    height, width = colour.shape[:2]
    fl_height, fl_width = fl.shape
    marked = np.empty((fl_height, fl_width, 2), np.uint8)
    marked[:, :, 0] = fl >> 8  # 8-bit grey
    marked[:, :, 1] = 255  # A second plane, all 255: after the move it says where the FL picture is
    moved = cv2.warpPerspective(marked, matrix((fl_width, fl_height), (width, height), values), (width, height))
    grey, covered = cv2.split(moved)
    blended = cv2.addWeighted(colour, 1 - OPACITY, cv2.cvtColor(grey, cv2.COLOR_GRAY2BGR), OPACITY, 0)
    shown = colour.copy()
    cv2.copyTo(blended, cv2.compare(covered, 127, cv2.CMP_GT), shown)  # Only where the FL picture is
    return shown
