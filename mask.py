"""Run the camera UI with a live, colour-guided fluorescence mask."""

from functools import partial
from threading import Lock

import cv2
import numpy as np


# Matching landmarks in the reference pair: IMX412C 4032x3040 and
# TEVS-AR0822-M 1920x1080, both captured on 2026-12-06 at 22:16:50.
# Coordinates use the original sensor orientation and 640 px wide thumbnails.
COLOR_REFERENCE = np.float32([(200, 290), (303, 295), (199, 333)])
FL_REFERENCE = np.float32([(244, 291), (247, 207), (271, 292)])
COLOR_REFERENCE_SIZE = (640, 483)
FL_REFERENCE_SIZE = (640, 360)
COLOR_TO_FL = cv2.getAffineTransform(COLOR_REFERENCE, FL_REFERENCE)


def find_rectangle(color):
    """Find a dark, approximately rectangular contour near the image centre."""
    width = 320
    height = max(1, round(width * color.shape[0] / color.shape[1]))
    small = cv2.resize(color, (width, height), interpolation=cv2.INTER_AREA)
    gray = cv2.cvtColor(small, cv2.COLOR_BGR2GRAY)
    gray = cv2.GaussianBlur(gray, (3, 3), 0)
    left, top = width // 20, height // 20
    region = gray[top:height - top, left:width - left]
    dark, light = np.percentile(region, (10, 85))
    if light - dark < 8:
        return None
    kernel = cv2.getStructuringElement(cv2.MORPH_RECT, (5, 5))

    best = None
    best_score = 0
    # Exposure and shadows can join the rectangle to the surrounding fixtures
    # at one cutoff and leave a clean outline at another.
    for fraction in (0.18, 0.30, 0.42, 0.54, 0.66):
        binary = cv2.inRange(region, 0, dark + fraction * (light - dark))
        binary = cv2.morphologyEx(binary, cv2.MORPH_CLOSE, kernel)
        contours, _ = cv2.findContours(binary, cv2.RETR_EXTERNAL, cv2.CHAIN_APPROX_SIMPLE)
        for contour in contours:
            x, y, w, h = cv2.boundingRect(contour)
            if x == 0 or y == 0 or x + w == region.shape[1] or y + h == region.shape[0]:
                continue
            area = cv2.contourArea(contour)
            fill = area / (w * h)
            if not (0.015 <= area / (width * height) <= 0.45 and fill >= 0.72):
                continue
            if not 1.2 <= max(w, h) / min(w, h) <= 3.5:
                continue
            center_x = (left + x + w / 2) / width
            center_y = (top + y + h / 2) / height
            distance = np.hypot(center_x - 0.5, center_y - 0.58)
            if distance > 0.30:
                continue
            score = area * fill**3 / (1 + 12 * distance)
            if score > best_score:
                best = (left + x, top + y, w, h)
                best_score = score
    if best is None:
        return None
    x, y, w, h = best
    corners = np.float32([(x, y), (x + w, y), (x + w, y + h), (x, y + h)])
    return corners / np.float32([width, height])


def fl_box(color, color_size):
    """Map the detected rectangle to normalized FL coordinates, with padding."""
    corners = find_rectangle(color)
    if corners is None:
        return None

    # IMX412 modes crop about the centre of the full sensor.
    color_width, color_height = color_size
    sensor_size = np.array([4032, 3040])
    crop_size = np.array([color_width, color_height])
    sensor_corners = (corners * crop_size + (sensor_size - crop_size) / 2) / sensor_size
    reference_corners = sensor_corners * COLOR_REFERENCE_SIZE
    projected = cv2.transform(reference_corners[None], COLOR_TO_FL)[0] / FL_REFERENCE_SIZE
    low, high = projected.min(axis=0), projected.max(axis=0)
    padding = 0.08 * (high - low)
    return low - padding, high + padding


class FluorescenceMask:
    def __init__(self):
        self.lock = Lock()
        self.bounds = None
        self.last_color = None
        self.searching = False
        print("FL mask: waiting for a color frame", flush=True)

    def __call__(self, cameras):
        # Capture and live preview can both ask for the mask.
        with self.lock:
            if self.bounds is None:
                color_cam = cameras.get("color")
                color = color_cam["shown"] if color_cam is not None else None
                if color is not None and color is not self.last_color:
                    if not self.searching:
                        print("FL mask: searching for the rectangle", flush=True)
                        self.searching = True
                    self.bounds = fl_box(color, (color_cam["width"], color_cam["height"]))
                    self.last_color = color if self.bounds is None else None
                    if self.bounds is not None:
                        print("FL mask: locked onto the rectangle", flush=True)
            return partial(self.apply, self.bounds)

    @staticmethod
    def apply(bounds, frame):
        masked = np.zeros_like(frame)
        if bounds is not None:
            height, width = frame.shape
            low, high = np.clip(bounds, 0, 1) * (width, height)
            x1, y1 = np.floor(low).astype(int)
            x2, y2 = np.ceil(high).astype(int)
            masked[y1:y2, x1:x2] = frame[y1:y2, x1:x2]
        return masked


if __name__ == "__main__":
    import camera_ui

    camera_ui.main(FluorescenceMask())
