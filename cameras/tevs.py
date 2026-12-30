"""TEVS ONLY: TechNexion TEVS-AR0822-M, the mono fluorescence camera ("fl"), RAW10. imx412.py has the same names.

RAW10 bypasses the sensor's ISP, the only place its auto exposure works, so exposure is manual.
"""
from pathlib import Path

import numpy as np

from . import shared

NAME, SENSOR, MONO = "fl", "TEVS-AR0822-M", True
TITLE = "FL: TEVS-AR0822-M (mono)"
ENTITY = r"tevs \S+"  # Media entity, e.g. 'tevs 9-0048': driver, I2C bus, address
MBUS_FORMAT = "SGRBG10_1X10"  # Pi: sensor -> receiver
PIXEL_FORMAT = "BA10" if shared.IS_JETSON else "GR16"  # Receiver -> memory
START = (1920, 1080, 24)  # Width, height, frames per second
_RATES = [60, 30, 24, 20, 15, 10, 5]
MODES = {"640x480": _RATES, "1280x720": _RATES, "1920x1080": _RATES, "2560x1440": _RATES[1:], "3840x2160": _RATES[4:]}  # The driver's sizes and the frame rates each allows
MOUNTED = 180  # Degrees clockwise that turn this camera's picture upright, as the prototype holds it: 0 or 180, the same for both cameras
BUFFERS = 8  # Driver buffers: frames are 17 ms apart
EXPOSURE_US = 4000
GAIN_RANGE = (1, 64, 1, "x")  # Lowest, highest, step, unit
PREVIEW_FORMAT = "GRAY16_LE"  # GStreamer's name for what preview() returns


def configure_pi(media, entity, subdev, width, height, fps, exposure):
    shared.wire_pi(media, entity, MBUS_FORMAT, width, height, rate=f"@1/{fps}" if fps else "")
    shared.set_controls(subdev, exposure_mode=0, exposure=exposure)  # 0 = manual; otherwise the exposure is ignored


def configure_jetson(subdev, fps, exposure):
    shared.set_controls(subdev, exposure_mode=0, exposure=exposure, **({"max_fps": fps} if fps else {}))


def streaming_jetson(subdev, fps):  # Once frames flow: starting puts a rate the driver does not list (24) back to 60, but the sensor takes any
    if fps:
        shared.set_controls(subdev, max_fps=fps)


def gain_control(gain):  # (driver control, its value) for a gain in GAIN_RANGE's unit
    return "gain", round(gain)


SHADOWS = Path.home() / "Desktop" / "PATH-captures" / "fl_flat.npy"  # What part of the light reaches each pixel, 1 = all: dirt near the sensor casts shadows
_shadows = np.load(SHADOWS) if SHADOWS.exists() else None  # Read once, at start


def cleaned(frame):  # As 32-bit floats, with the shadows of the dirt taken out if they were measured at this size
    frame = frame.astype(np.float32)
    if _shadows is not None and _shadows.shape == frame.shape:
        frame /= _shadows
    return frame


def preview(frame, step):  # Live view: every step-th pixel, shadows taken out, brightness stretched, 16-bit grey
    return shared.stretch(cleaned(frame)[::step, ::step], np.uint16)


def preview_pixel(step):  # Where preview()'s pixels lie in the frame: (frame pixels from one to the next, the first one's centre). For align.py
    return step, 0


def picture(frame):  # For Capture's .png: the live view's picture at full size, brightness stretched, 16-bit grey
    return shared.stretch(cleaned(frame), np.uint16)


def to_image(frame):  # For cv2.imwrite, values unchanged. Mono: nothing to do
    return frame
