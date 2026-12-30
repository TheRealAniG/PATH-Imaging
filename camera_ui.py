"""Both cameras live in one window: size, frame rate, exposure and gain per camera, the measured frame rate, Capture
and Record. Below the cameras, the two LEDs: on/off, PWM frequency and duty cycle each (pwm.py, Pi only). For BOTH cameras: what differs comes from cameras/tevs.py and cameras/imx412.py through CAMERAS[name].
This file is the window; dual_stream.py runs the cameras and recording.py writes the recordings.

Capture saves each camera's latest frame under ~/Desktop/PATH-captures/<sensor>/<time>/ as .png and .raw. The .png is
the picture the window shows, at full size (FL 16-bit grey; colour 8-bit, demosaiced, white balanced): its brightest
pixels are stretched to white frame by frame, so a dim frame is still visible but brightness cannot be compared
between PNGs. The .raw is what the camera measured: 16-bit little-endian 10-bit values, row by row, no header.

Record saves every frame until it is pressed again, as lossless .j2ks. The Jetson's GPU compresses the frames as they
come. Where there is no GPU (the Pi) every frame is first stored raw and compressed in the background, which goes on
after Stop: the status line counts the frames still waiting, and closing the window waits for them. An .mp4 of the
live view, to watch, is made beside the recording right after Stop (see recording.py). The status line also counts
the frames lost, and recording stops by itself when the disk is nearly full.

The LEDs start off and go off when the window closes. Their frequency and duty cycle are not saved with a capture or
a recording.

A click on a camera's video turns its view 90 degrees clockwise. Only the view: what Capture and Record save, and the
.mp4, stay as the sensor delivers them. A recording's header notes the turn as view_rotation.

Aligned view opens a second window: the FL picture laid over the colour one, half see-through, and sliders that
move it (align.py). With a calibration (calibrate.py makes ~/Desktop/PATH-captures/calibration.json, read each time
the view opens) the FL picture is placed for the Distance slider's plane and the six other sliders fine-tune; without
one, or at camera sizes it was not made for, only the six sliders place it and the note under the picture says why.
Automatic distance moves the Distance slider by itself, a few times a second: to where the two pictures match best
(align.find_distance()). It needs a little light that the FL camera sees, and averages its frames when there is not much;
with too little to match it keeps the last distance. It also follows the cameras when they turn against each other in
their mounts (align.find_twist()).
Surface shape lays the FL picture over the shape a neural network sees in the colour picture (depth.py) instead of a
flat plane, with its middle at the Distance slider's value. Show depth shows that shape instead of the overlay.
Also only a view, not turned by the clicks above, and the sliders start over at every run.

Capture with light switches on the power supply's channels 2 and 3 (psu_control.py) with the volts and amps in the
Light row, saves each camera's newest frame 1 s later, and switches everything off after 3 s. The supply is watched
the whole time; if an output goes above its setting or switches itself off, the light stops at once, the picture is
kept, and the status line says so. Beside each picture, <name>_light.txt notes the settings and how it went. At start
the supply is reset and checked (psu_init()); without it, the Light row is greyed out and says why.

Picking a size or frame rate restarts that camera. Close the window or press Ctrl+C to stop.
Run: uv run python camera_ui.py   (Jetson: .venv/bin/python camera_ui.py)
"""
from pathlib import Path
import shutil
import signal
import subprocess
import threading
import time

import cv2
import gi
import numpy as np
gi.require_version("Gtk", "3.0")
from gi.repository import GLib, Gst, Gtk, Pango

import align
from cameras import CAMERAS, imx412, shared, tevs
import depth
import dual_stream
import pwm
import recording
try:
    import psu_control  # Opens the supply as it is imported
    PSU_MISSING = None
except OSError as error:  # Not plugged in, or no permission: see psu_control.py
    psu_control = None
    PSU_MISSING = f"No power supply: {error}"

CAPTURES = Path.home() / "Desktop" / "PATH-captures"
LEAST_FREE = 10e9  # Recording stops by itself when the disk has fewer bytes free than this
FOLLOW_SECONDS = 0.25  # Automatic distance looks for a new distance at most this often
TWIST_SECONDS = 4  # and for a twist between the cameras this often
SAME_TWIST = 0.6  # Degrees: two looks in a row must agree this well before a twist is used
SHAPE_SECONDS = 0.1  # Surface shape starts a new picture at most this often: the GPU also compresses recordings
POWER_HINT = ""  # Added to the dropped-frames message when the Jetson is not in its fastest power mode
if shared.IS_JETSON:
    power_mode = subprocess.run(["nvpmodel", "-q"], capture_output=True, text=True).stdout
    if "MAXN" not in power_mode:
        POWER_HINT = " (power mode is not MAXN_SUPER: sudo nvpmodel -m 2)"

cams = {}  # By camera name: the cameras that are streaming, each the cam that dual_stream.start() returned
columns = {}  # By camera name: its widgets, see add_column()
leds = {}  # By LED name: its widgets, see add_led()
helpers = []  # The aligned view's background threads, each with the Event that ends it: see start_helper()
aligned = {}  # The aligned view's parts, see add_aligned()
light = {}  # The Light row's boxes by name ("V2", "A2", "V3", "A3"), see add_light()
making = {}  # After Record stops, until its frames are compressed and its .mp4s made: see stop_recording()

window = Gtk.Window(title="PATH Imaging cameras")
window.set_default_size(1200, 680)  # When it is not maximized
window.maximize()  # Fits any screen; the Jetson's is 1280 x 800
page = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=12, margin=12)
row = Gtk.Box(spacing=12, homogeneous=True)  # One column per camera, see add_column()
led_row = Gtk.Box(spacing=6)  # Under the cameras: see add_led()
led_note = Gtk.Label()  # At its end: why the LEDs cannot be driven, or what the last change failed with
light_row = Gtk.Box(spacing=6)  # Under the LEDs: the power supply's channels 2 and 3 for Capture with light
light_note = Gtk.Label()  # At its end: why there is no supply
bar = Gtk.Box(spacing=12)  # Along the bottom
capture_button = Gtk.Button(label="Capture")
light_button = Gtk.Button(label="Capture with light")
record_button = Gtk.ToggleButton(label="Record")
align_button = Gtk.ToggleButton(label="Aligned view")
status = Gtk.Label()
bar.pack_start(capture_button, False, False, 0)
bar.pack_start(light_button, False, False, 0)
bar.pack_start(record_button, False, False, 0)
bar.pack_start(align_button, False, False, 0)
for label in (light_note, status):  # Long texts go on over the next line: on one line they made the window wider than the screen
    label.set_xalign(0)
    label.set_line_wrap(True)
    label.set_line_wrap_mode(Pango.WrapMode.WORD_CHAR)  # Paths have no spaces
page.pack_start(row, True, True, 0)
# page.pack_start(led_row, False, False, 0)  # PWM LED row hidden for now: see the commented lines at the end
page.pack_start(light_row, False, False, 0)
page.pack_start(bar, False, False, 0)
page.pack_start(status, False, False, 0)
window.add(page)


def add_column(name):
    """One camera's part of the window: title, live video, controls, info line. Picking the start size at the end
    starts the camera."""
    camera = CAMERAS[name]
    title = Gtk.Label()
    title.set_markup(f"<b>{camera.TITLE}</b>")
    slot = Gtk.Box()  # restart() puts the live video here, or "Camera not found"
    clicks = Gtk.EventBox()  # Around the video, to hear the clicks on it: see rotate()
    clicks.add(slot)
    clicks.set_above_child(True)  # Otherwise the video takes the clicks itself
    clicks.set_tooltip_text("Click to turn the view 90° clockwise")
    sizes = Gtk.ComboBoxText()
    for size in camera.MODES:
        sizes.append(size, size.replace("x", " x "))
    rates = Gtk.ComboBoxText()  # pick_size() fills it in
    exposure = Gtk.SpinButton.new_with_range(1, 1000000, 500)
    exposure.set_value(camera.EXPOSURE_US)
    low, high, step, unit = camera.GAIN_RANGE
    gain = Gtk.SpinButton.new_with_range(low, high, step)
    info = Gtk.Label(xalign=0)

    controls = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=6)  # Two lines: on one the window got wider than the screen
    for widgets in ([Gtk.Label(label="Size"), sizes, Gtk.Label(label="Frame rate"), rates],
                    [Gtk.Label(label="Exposure µs"), exposure, Gtk.Label(label=f"Gain {unit}"), gain]):
        line = Gtk.Box(spacing=6)
        for widget in widgets:
            line.pack_start(widget, False, False, 0)
        controls.pack_start(line, False, False, 0)
    box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=6)
    box.pack_start(title, False, False, 0)
    box.pack_start(clicks, True, True, 0)  # The video gets the spare room
    box.pack_start(controls, False, False, 0)
    box.pack_start(info, False, False, 0)
    row.pack_start(box, True, True, 0)  # Before the camera starts: outside the window the video opens one of its own

    columns[name] = {"sizes": sizes, "rates": rates, "slot": slot, "info": info, "exposure": exposure, "gain": gain,
                     "rotation": camera.MOUNTED}  # Degrees clockwise the view is turned: kept here so a restart keeps it
    sizes.connect("changed", pick_size, name)  # GTK then calls pick_size(sizes, name)
    rates.connect("changed", pick_rate, name)
    clicks.connect("button-press-event", rotate, name)
    exposure.connect("value-changed", change_exposure, name)
    gain.connect("value-changed", change_gain, name)
    width, height, fps = camera.START
    sizes.set_active_id(f"{width}x{height}")  # Fills in the frame rates, which starts the camera


def pick_size(sizes, name):
    """A size was picked: offer the frame rates it allows, keeping the current one if it is among them.
    That picks a rate, which starts the camera again."""
    camera = CAMERAS[name]
    rates = columns[name]["rates"]
    keep = rates.get_active_id()
    if keep is None:  # At startup: the camera's own start rate
        start_width, start_height, start_fps = camera.START
        if start_fps is None:  # Fastest, which the list calls 0
            start_fps = 0
        keep = str(start_fps)
    rates.remove_all()  # Fires "changed" with nothing picked, which pick_rate() ignores
    for fps in camera.MODES[sizes.get_active_id()]:
        if fps == 0:
            label = "max"
        else:
            label = f"{fps} fps"
        rates.append(str(fps), label)
    kept = rates.set_active_id(keep)
    if not kept:  # This size does not allow that rate: take its first
        rates.set_active(0)


def pick_rate(rates, name):  # Also called with nothing picked, while pick_size() refills the list
    if rates.get_active_id() is not None:
        restart(name)


def restart(name):
    """Stop the camera if it is streaming, then start it with what its column shows. Also its first start."""
    column = columns[name]
    slot = column["slot"]
    if name in cams:
        old = cams.pop(name)  # Forgotten first: if anything below fails, no closed camera is left in cams
        dual_stream.close(old)
    for child in slot.get_children():  # The old video, or "Camera not found"
        slot.remove(child)
    column["info"].set_text("")
    width, height = column["sizes"].get_active_id().split("x")  # The id is like "1920x1080"
    fps = int(column["rates"].get_active_id())  # 0 = fastest
    exposure = int(column["exposure"].get_value())
    cam = dual_stream.start(name, int(width), int(height), fps, sink=dual_stream.GTK_SINK, exposure=exposure)
    if cam is None:
        slot.pack_start(Gtk.Label(label="Camera not found"), True, True, 0)
        slot.show_all()  # A new widget stays hidden until it is shown
        return
    slot.pack_start(dual_stream.video_widget(cam), True, True, 0)
    slot.show_all()
    dual_stream.set_gain(cam, column["gain"].get_value())
    dual_stream.set_rotation(cam, column["rotation"])
    dual_stream.play(cam)  # Only once the video widget is inside the window
    cams[name] = cam


def add_led(name):
    """One LED's part of the LED row: on/off, PWM frequency, duty cycle. It starts off."""
    on = Gtk.CheckButton(label=name)
    low, high = pwm.FREQUENCY_RANGE
    frequency = Gtk.SpinButton.new_with_range(low, high, 10)
    frequency.set_value(pwm.FREQUENCY_HZ)
    duty = Gtk.SpinButton.new_with_range(0, 100, 1)
    duty.set_digits(1)  # Typed in, tenths of a percent are kept
    duty.set_value(pwm.DUTY_PERCENT)
    for widget in [on, Gtk.Label(label="Frequency Hz"), frequency, Gtk.Label(label="Duty %"), duty]:
        led_row.pack_start(widget, False, False, 0)
        widget.set_sensitive(pwm.unavailable() is None)
    duty.set_margin_end(18)  # A gap before the next LED
    leds[name] = {"on": on, "frequency": frequency, "duty": duty}
    on.connect("toggled", change_led, name)  # GTK then calls change_led(on, name)
    frequency.connect("value-changed", change_led, name)
    duty.connect("value-changed", change_led, name)
    if pwm.unavailable() is None:
        change_led(on, name)  # Off for real: a run that was killed leaves its LED on


def change_led(widget, name):  # Its box was ticked or one of its numbers changed: send all three
    led = leds[name]
    try:
        pwm.set(name, led["frequency"].get_value(), led["duty"].get_value(), led["on"].get_active())
        led_note.set_text("")
    except OSError as error:  # Not allowed to write, or the kernel refused the values
        led_note.set_text(f"{name}: {error}")


def add_aligned():
    """The aligned view's own window, hidden until its button is pressed: the overlay, a note, the sliders, Reset."""
    view = dual_stream.start_pictures()
    note = Gtk.Label(xalign=0)
    note.set_line_wrap(True)
    grid = Gtk.Grid(column_spacing=12)
    sliders = {}  # By slider name
    for line, name in enumerate(align.SLIDERS):
        label, low, high, step, start = align.SLIDERS[name]
        slider = Gtk.Scale.new_with_range(Gtk.Orientation.HORIZONTAL, low, high, step)  # Arrow keys move it one step
        slider.set_value(start)
        slider.set_value_pos(Gtk.PositionType.RIGHT)
        slider.set_hexpand(True)
        grid.attach(Gtk.Label(label=label, xalign=0), 0, line, 1, 1)  # Column, row, columns wide, rows high
        grid.attach(slider, 1, line, 1, 1)
        sliders[name] = slider
    reset = Gtk.Button(label="Reset")
    auto = Gtk.CheckButton(label="Automatic distance")
    buttons = Gtk.Box(spacing=12)
    buttons.pack_start(reset, False, False, 0)
    buttons.pack_start(auto, False, False, 0)
    shape = Gtk.CheckButton(label="Surface shape (UniDepth)")
    buttons.pack_start(shape, False, False, 0)
    show_depth = Gtk.CheckButton(label="Show depth")
    buttons.pack_start(show_depth, False, False, 0)
    box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=6, margin=12)
    box.pack_start(dual_stream.video_widget(view), True, True, 0)
    box.pack_start(note, False, False, 0)
    box.pack_start(grid, False, False, 0)
    box.pack_start(buttons, False, False, 0)
    box.show_all()  # Its window stays hidden
    aligned_window = Gtk.Window(title="PATH Imaging aligned view")
    aligned_window.set_default_size(900, 700)
    aligned_window.add(box)
    aligned.update(window=aligned_window, view=view, note=note, sliders=sliders,
                   calibration=None,  # align.load()'s, or None: see toggle_aligned()
                   turned=None,  # The calibration with the twist found since, or the calibration itself
                   twist=(0, 0),  # As align.twisted() takes it
                   problem="",  # Why there is no calibration, for the note
                   auto=auto,
                   shape=shape,
                   show_depth=show_depth,  # Ticked: the colour picture and its depth map instead of the overlay
                   depth=None,  # follow_shape()'s newest depth map, or None: then the surface is a plane
                   shape_stop=None,  # Set to end the follow_shape() that is running
                   shape_note="",  # What it said last, for the note
                   pair=None,  # What the background threads work on: align.find_distance()'s arguments, or None without a calibration
                   stop=None,  # Set to end the follow_distance() that is running
                   found="",  # What it said last, for the note
                   drawn=None)  # drawn: the two pictures, slider values, calibration and depth map of the overlay on show, see draw_aligned()
    reset.connect("clicked", reset_aligned)
    auto.connect("toggled", toggle_auto)
    shape.connect("toggled", toggle_shape)
    shape.set_tooltip_text(depth.unavailable())
    aligned_window.connect("delete-event", close_aligned)
    align_button.connect("toggled", toggle_aligned)


def toggle_aligned(button):
    if button.get_active():
        try:  # Each time the view opens, so a new calibration needs no restart
            aligned["calibration"] = align.load()
            aligned["problem"] = "" if aligned["calibration"] else f"No calibration ({align.CALIBRATION}): sliders only"
        except (OSError, ValueError, KeyError) as error:  # Not readable, or not a calibration file
            aligned["calibration"] = None
            aligned["problem"] = f"Calibration not read ({align.CALIBRATION}: {error!r}): sliders only"
        aligned["turned"] = aligned["calibration"]
        aligned["twist"] = (0, 0)
        aligned["window"].show()
        aligned["view"]["pipeline"].set_state(Gst.State.PLAYING)  # Only once the video widget is on the screen
        aligned["drawn"] = None
        aligned["timer"] = GLib.timeout_add(1000 // dual_stream.DISPLAY_FPS, draw_aligned)
    else:
        aligned["auto"].set_active(False)
        aligned["shape"].set_active(False)
        GLib.source_remove(aligned["timer"])
        aligned["window"].hide()


def close_aligned(aligned_window, event):  # Its window's close button: like pressing Aligned view again
    align_button.set_active(False)
    return True  # Keeps GTK from destroying the window: it is only hidden


def reset_aligned(button):
    for name, slider in aligned["sliders"].items():
        slider.set_value(align.SLIDERS[name][4])  # Its value at start


def start_helper(work, stop):
    helper = threading.Thread(target=work, args=[stop])
    helper.start()
    helpers[:] = [each for each in helpers if each[0].is_alive()] + [(helper, stop)]


def stop_helpers():  # As the program ends: Python must not end while they work, or it hangs with the cameras still taken
    for helper, stop in helpers:
        stop.set()
    for helper, stop in helpers:
        helper.join()


def toggle_auto(button):
    aligned["found"] = ""
    if button.get_active():
        aligned["stop"] = threading.Event()
        start_helper(follow_distance, aligned["stop"])
    else:
        aligned["stop"].set()


def follow_distance(stop):  # In a background thread, which may not touch GTK: idle_add has the main thread do it
    recent = []  # The last three distances found: their middle one is used, so one wrong one does not show
    seen_twist = None  # The last look's, used once the next one agrees
    looked = 0
    while not stop.wait(FOLLOW_SECONDS):
        pair = aligned["pair"]  # Read once: draw_aligned() replaces it
        if pair is None:
            continue
        try:
            colour, fl, calibration, pixels, surface = pair
            average = cams[tevs.NAME]["average"] if tevs.NAME in cams else None
            if average is not None:
                fl = tevs.preview(average, cams[tevs.NAME]["step"])
            if time.monotonic() - looked > TWIST_SECONDS and aligned["calibration"] is not None:
                looked = time.monotonic()
                found = align.find_twist(colour, fl, aligned["calibration"], pixels)
                twist = found[0] if found else None
                if twist and seen_twist and max(abs(a - b) for a, b in zip(twist, seen_twist)) < SAME_TWIST:
                    twist = tuple((a + b) / 2 for a, b in zip(twist, seen_twist))
                    if max(abs(a - b) for a, b in zip(twist, aligned["twist"])) > 0.15:  # Otherwise it only trembles
                        GLib.idle_add(use_twist, stop, twist)
                        recent = []
                seen_twist = twist
            distance = align.find_distance(colour, fl, calibration, pixels, surface)
        except Exception as error:  # Said in the note: otherwise the last distance would go on looking like a live one
            GLib.idle_add(use_distance, stop, None, f"AUTOMATIC DISTANCE STOPPED: {error}")
            return
        if distance is not None:
            recent = recent[-2:] + [distance]
            distance = sorted(recent)[len(recent) // 2]
        GLib.idle_add(use_distance, stop, distance)


def use_twist(stop, twist):
    if not stop.is_set() and aligned["calibration"] is not None:
        aligned["twist"] = twist
        aligned["turned"] = align.twisted(aligned["calibration"], twist)
    return False  # Called through GLib.idle_add: once


def use_distance(stop, distance, problem=""):
    if not stop.is_set():
        if problem:
            aligned["found"] = f"  ·  {problem}"
        elif distance is None:
            aligned["found"] = "  ·  TOO LITTLE TO MATCH: distance kept, not measured"
        else:
            aligned["found"] = f"  ·  automatic: {distance:.0f} mm"
            aligned["sliders"]["distance"].set_value(distance)
    return False  # Called through GLib.idle_add: once


def toggle_shape(button):
    aligned["depth"] = None
    aligned["shape_note"] = ""
    if button.get_active():
        aligned["shape_note"] = "  ·  starting UniDepth ..."
        aligned["shape_stop"] = threading.Event()
        start_helper(follow_shape, aligned["shape_stop"])
    else:
        aligned["shape_stop"].set()


def follow_shape(stop):  # In a background thread, which may not touch GTK: idle_add has the main thread do it
    surface = made_for = shape = None
    times = []  # When the last pictures were done, to say how many a second
    try:
        while not stop.wait(SHAPE_SECONDS if not times else max(0, times[-1] + SHAPE_SECONDS - time.monotonic())):
            pair = aligned["pair"]  # Read once: draw_aligned() replaces it
            if pair is None:
                times = []
                continue
            colour, calibration = pair[0], pair[2]
            if made_for is not calibration[imx412.NAME]:  # The first picture, or a new calibration
                if surface:
                    surface.close()
                size = (colour.shape[1], colour.shape[0])
                surface = depth.Depth(align.preview_matrix(calibration[imx412.NAME]["matrix"], pair[3][imx412.NAME]), size, imx412.MOUNTED == 180)
                made_for = calibration[imx412.NAME]
            metres = surface.ask(colour)
            shape = depth.steadied(shape, metres)
            times = times[-10:] + [time.monotonic()]
            rate = (len(times) - 1) / (times[-1] - times[0]) if len(times) > 1 else 0
            GLib.idle_add(use_shape, stop, shape, f"  ·  shape: {rate:.1f} a second (its own distance, not used: {np.median(metres) * 1000:.0f} mm)")
    except Exception as error:  # Said in the note, and back to a plane: otherwise an old shape would stay in use
        GLib.idle_add(use_shape, stop, None, f"  ·  SURFACE SHAPE STOPPED, using a plane: {error}")
    finally:
        if surface:
            surface.close()


def use_shape(stop, shape, note):
    if not stop.is_set():
        aligned["depth"] = shape
        aligned["shape_note"] = note
    return False  # Called through GLib.idle_add: once


def draw_aligned():  # While the aligned view is open, as often as the live views get a picture
    colour = None
    fl = None
    if imx412.NAME in cams and tevs.NAME in cams:
        colour = cams[imx412.NAME]["shown"]  # Read once each: the capture threads replace them
        fl = cams[tevs.NAME]["shown"]
    if colour is None or fl is None:
        aligned["note"].set_text("Needs both cameras streaming")
        aligned["pair"] = None
        return True  # Keep being called
    calibration = aligned["turned"]
    note = aligned["problem"]
    cams[tevs.NAME]["averaging"] = aligned["auto"].get_active()
    pixels = {}  # By camera name: where its preview's pixels lie in its frames, which the calibration is for
    if calibration is not None:
        sizes = {}
        for name in (tevs.NAME, imx412.NAME):
            cam = cams[name]
            sizes[name] = (cam["width"], cam["height"])
            pixels[name] = CAMERAS[name].preview_pixel(cam["step"])
        problem = align.unusable(calibration, sizes)
        if problem:
            calibration = None
            note = f"Calibration not used ({problem}): sliders only"
        else:
            note = f"Calibrated ({calibration['file']}, error {calibration['error']:.2f} px): Distance places, the other sliders fine-tune"
            if aligned["twist"] != (0, 0):
                note += f"  ·  cameras turned since: {aligned['twist'][1]:+.1f}° around, {aligned['twist'][0]:+.1f}° up/down, corrected"
    aligned["note"].set_text(note + aligned["found"] + aligned["shape_note"])
    surface = aligned["depth"] if calibration is not None else None
    aligned["pair"] = None if calibration is None else (colour, fl, calibration, pixels, surface)
    aligned["auto"].set_sensitive(calibration is not None)
    aligned["shape"].set_sensitive(calibration is not None and depth.unavailable() is None)
    aligned["sliders"]["distance"].set_sensitive(calibration is not None and not aligned["auto"].get_active())  # Greyed out: it does nothing without a calibration, and automatic moves it
    values = {}
    for name, slider in aligned["sliders"].items():
        values[name] = slider.get_value()
    aligned["show_depth"].set_sensitive(surface is not None)
    if surface is not None and aligned["show_depth"].get_active():
        if imx412.MOUNTED == 180:
            colour, surface = cv2.rotate(colour, cv2.ROTATE_180), cv2.rotate(surface, cv2.ROTATE_180)
        dual_stream.show_picture(aligned["view"], align.depth_picture(colour, surface, values["distance"]))
        aligned["drawn"] = None
        return True
    drawn = aligned["drawn"]
    if drawn is None or drawn[0] is not colour or drawn[1] is not fl or drawn[2] != values or drawn[3] is not calibration or drawn[4] is not surface:  # Otherwise nothing new to show
        if imx412.MOUNTED == 180:
            shown = cv2.rotate(align.overlay(colour, fl, align.upside_down(values), calibration, pixels, surface), cv2.ROTATE_180)
        else:
            shown = align.overlay(colour, fl, values, calibration, pixels, surface)
        dual_stream.show_picture(aligned["view"], shown)
        aligned["drawn"] = (colour, fl, values, calibration, surface)
    return True


def rotate(clicks, event, name):  # The video was clicked: a quarter turn clockwise, and after 270 degrees back to 0
    column = columns[name]
    column["rotation"] = (column["rotation"] + 90) % 360
    if name in cams:
        dual_stream.set_rotation(cams[name], column["rotation"])


def change_exposure(exposure, name):  # Nothing to do for a camera that was not found
    if name in cams:
        dual_stream.set_exposure(cams[name], int(exposure.get_value()))


def change_gain(gain, name):
    if name in cams:
        dual_stream.set_gain(cams[name], gain.get_value())


def gain_text(cam):  # Like "2.5x"; the colour camera on the Pi: "12dB"
    low, high, step, unit = CAMERAS[cam["name"]].GAIN_RANGE
    gain = cam["gain"]
    return f"{gain:g}{unit}"  # :g writes 4.0 as 4


def file_path(cam, stamp):
    """Where a capture or a recording of this camera goes, without the ending. A gain like 2.5x puts a dot in the
    name, so the endings (.raw, .png, .j2ks) are added as text."""
    sensor = CAMERAS[cam["name"]].SENSOR
    width = cam["width"]
    height = cam["height"]
    if cam["fps"] == 0:
        rate = "max"
    else:
        rate = cam["fps"]
    exposure = cam["exposure"]
    gain = gain_text(cam)
    return str(CAPTURES / sensor / stamp / f"{width}x{height}_{rate}fps_{exposure}us_{gain}")


def capture(button):  # Each camera's newest frame, saved in the background so the live views do not pause
    stamp = time.strftime("%Y-%m-%d_%H-%M-%S")
    for cam in cams.values():
        frame = cam["last"]
        if frame is not None:
            path = file_path(cam, stamp)
            threading.Thread(target=save, args=[cam["name"], frame, path]).start()
    status.set_text(f"Saving {stamp} ...")


def add_light():
    """The Light row: volts and amps for the power supply's channels 2 and 3, which Capture with light uses."""
    volt_low, volt_high = psu_control.VOLT_RANGE if psu_control else (0, 30.9)
    curr_low, curr_high = psu_control.CURR_RANGE if psu_control else (0.001, 1)
    light_row.pack_start(Gtk.Label(label="Light"), False, False, 0)
    for channel in (2, 3):
        volts = Gtk.SpinButton.new_with_range(volt_low, volt_high, 0.1)
        volts.set_digits(2)
        volts.set_value(0)  # Nothing lights until real values are typed
        amps = Gtk.SpinButton.new_with_range(curr_low, curr_high, 0.01)
        amps.set_digits(3)
        amps.set_value(0.1)
        for widget in [Gtk.Label(label=f"CH{channel} V"), volts, Gtk.Label(label="A"), amps]:
            light_row.pack_start(widget, False, False, 0)
        amps.set_margin_end(18)  # A gap before the next channel
        light[f"V{channel}"] = volts
        light[f"A{channel}"] = amps
    light_row.pack_start(light_note, True, True, 0)


def set_light_usable(usable, note=""):  # The Light row and its button: greyed out while the supply is busy or missing
    for box in light.values():
        box.set_sensitive(usable)
    light_button.set_sensitive(usable)
    light_note.set_text(note)
    return False  # Also called through GLib.idle_add: once


def start_psu():  # Once the window is up: reset the supply and check it, or grey out the Light row
    if psu_control is None:
        set_light_usable(False, PSU_MISSING)
        return False
    try:
        psu_control.psu_init()
        set_light_usable(True)
    except (AssertionError, OSError, ValueError) as error:  # Not our supply, not in its power-on state, or no answer
        set_light_usable(False, f"Power supply not ready: {error}")
    return False  # Called through GLib.idle_add: once


def capture_with_light(button):
    """Light on with the Light row's values, the picture 1 s later, light off after 3 s: in a background thread,
    since the supply is watched for those 3 s and the live views must not pause."""
    values = {name: box.get_value() for name, box in light.items()}
    chosen = list(cams.values())  # The cameras streaming now
    stamp = time.strftime("%Y-%m-%d_%H-%M-%S")
    set_light_usable(False, "light on ...")
    status.set_text(f"Capture with light {stamp} ...")
    threading.Thread(target=light_capture, args=[values, chosen, stamp]).start()


def light_capture(values, chosen, stamp):  # In a background thread, which may not touch GTK: idle_add has the main thread do it
    saved = []  # The paths the picture went to, without their endings
    saving = []  # Their save threads: the status line waits for them, so save()'s own message comes first

    def take():  # psu_control calls it 1 s after the light went on
        for cam in chosen:
            frame = cam["last"]
            if frame is not None:
                path = file_path(cam, stamp)
                saved.append(path)
                saver = threading.Thread(target=save, args=[cam["name"], frame, path])
                saver.start()
                saving.append(saver)

    try:
        problem = psu_control.psu_picture_setting(values["V2"], values["A2"], values["V3"], values["A3"], during=take)
    except (OSError, ValueError) as error:  # The supply stopped answering, or a value it does not take
        problem = f"power supply: {error}"
    for saver in saving:
        saver.join()
    settings = f"CH2 {values['V2']:g} V {values['A2']:g} A, CH3 {values['V3']:g} V {values['A3']:g} A"
    result = problem or "OK: the full 3 s, nothing exceeded"
    for path in saved:  # Beside each picture: how it was lit
        Path(path).parent.mkdir(parents=True, exist_ok=True)
        Path(path + "_light.txt").write_text(f"{settings}\n{result}\n")
    if not saved:
        text = f"Capture with light {stamp}: no picture taken. {result}"
    elif problem:
        text = f"Saved {CAPTURES}/*/{stamp}/ with light, LIGHT PROBLEM: {problem}"
    else:
        text = f"Saved {CAPTURES}/*/{stamp}/ with light ({settings})"
    GLib.idle_add(status.set_text, text)
    GLib.idle_add(set_light_usable, True)


def save(name, frame, path):  # In a background thread, which may not touch GTK: idle_add has the main thread do it
    folder = Path(path).parent
    folder.mkdir(parents=True, exist_ok=True)
    (frame >> 6).tofile(path + ".raw")  # True 10-bit values
    cv2.imwrite(path + ".png", CAMERAS[name].picture(frame))  # As the window shows it: unstretched, a dim scene looks black
    GLib.idle_add(status.set_text, f"Saved {CAPTURES}/*/{folder.name}/")


def toggle_record(button):
    on = button.get_active()
    for column in columns.values():  # Picking a size or rate restarts the camera, which would cut the recording
        column["sizes"].set_sensitive(not on)
        column["rates"].set_sensitive(not on)
    if on:
        button.set_label("Stop recording")
        start_recording()
    else:
        button.set_label("Record")
        stop_recording()


def start_recording():
    stamp = time.strftime("%Y-%m-%d_%H-%M-%S")
    made = {}  # By camera name
    for name, cam in cams.items():
        camera = CAMERAS[name]
        header = {  # Kept in the file
            "sensor": camera.SENSOR,
            "frame_rate": str(cam["fps"]),
            "exposure_us": cam["exposure"],
            "gain": gain_text(cam),
            "view_rotation": cam["rotation"],  # At the start. The frames are not turned
        }
        path = file_path(cam, stamp) + recording.SUFFIX
        made[name] = recording.Recorder(path, name, cam["height"], cam["width"], header, mono=camera.MONO)
    for name, recorder in made.items():  # Only once every GPU encoder is up: starting one briefly stalls the cameras
        cams[name]["recorder"] = recorder


def stop_recording():  # Also at exit. Does nothing when not recording
    recorders = active_recorders()
    for cam in cams.values():  # First tell the cameras to stop handing over frames, then close the files
        cam["recorder"] = None
    for recorder in recorders:
        recorder.close()  # GPU: writes the frames still waiting. Without one they are compressed in the background
    if recorders:
        making["recorders"] = recorders
        making["seconds"] = time.time() - recorders[0].started  # How long it recorded
        making["folder"] = recorders[0].path.parent.name
        making["note"] = ""  # Why it stopped, if not by the button
        show_recorded()


def show_recorded():  # The status line after Stop: once a second until the frames are compressed and the .mp4s made
    recorders = making["recorders"]
    folder = making["folder"]
    text = "Recorded " + recording_text(recorders, making["seconds"]) + f"  ·  {CAPTURES}/*/{folder}/" + making["note"]
    waiting = frames_waiting(recorders)
    if waiting and still_compressing(recorders):
        status.set_text(text + f"  ·  compressing, {waiting} frames left")
    elif waiting:  # Compressing ended early; the reason is in the text
        status.set_text(text + f"  ·  {waiting} frames not compressed: python recording.py FILE.j2ks --finish")
        making.clear()
    elif not mp4s_made(recorders):
        status.set_text(text + "  ·  making the .mp4s ...")
    else:
        error = mp4_error(recorders)
        if error:
            status.set_text(text + "  ·  " + error)
        else:
            status.set_text(text + "  ·  .mp4s ready")
        making.clear()


def active_recorders():  # One per camera while recording, otherwise none
    recorders = []
    for cam in cams.values():
        if cam["recorder"] is not None:
            recorders.append(cam["recorder"])
    return recorders


def frames_waiting(recorders):  # Without a GPU: frames stored on disk that are not compressed yet
    waiting = 0
    for recorder in recorders:
        waiting += recorder.waiting_frames
    return waiting


def still_compressing(recorders):  # True until every recorder's background compressing has ended
    for recorder in recorders:
        if not recorder.done.is_set():
            return True
    return False


def mp4s_made(recorders):  # True once every recorder's .mp4 is finished
    for recorder in recorders:
        if not recorder.video.done.is_set():
            return False
    return True


def mp4_error(recorders):  # Why a recording has no .mp4 (its tools are missing, or making it failed), or None
    for recorder in recorders:
        if recorder.video.error:
            return recorder.video.error
    return None


def recording_text(recorders, seconds):
    """For the status line: 12 s  ·  TEVS-AR0822-M 720 frames, IMX412C 240 frames (180 waiting)  ·  2.41 GB  ·  none lost"""
    frames = []
    errors = []
    dropped = 0
    skipped = 0
    total_bytes = 0
    for recorder in recorders:
        sensor = recorder.path.parent.parent.name  # The file is in <sensor>/<time>/
        waiting = recorder.waiting_frames  # Without a GPU: stored on disk, not compressed yet
        count = recorder.written + waiting
        if waiting:
            frames.append(f"{sensor} {count} frames ({waiting} waiting)")
        else:
            frames.append(f"{sensor} {count} frames")
        dropped += recorder.dropped
        skipped += recorder.skipped
        total_bytes += recorder.bytes
        if recorder.error:
            errors.append(recorder.error)
    lost = []
    if dropped:
        behind = recorders[0].behind  # "the encoder", or "the disk" where frames are stored first
        lost.append(f"{dropped} DROPPED: {behind} fell behind{POWER_HINT}")
    if skipped:
        lost.append(f"{skipped} skipped by a camera")
    if not lost:
        lost.append("none lost")
    gigabytes = total_bytes / 1e9
    parts = [f"{seconds:.0f} s", ", ".join(frames), f"{gigabytes:.2f} GB", ", ".join(lost)]
    return "  ·  ".join(parts + errors)


def update_info():  # Once a second: the measured frame rates, and the recording's progress
    for name, cam in cams.items():
        width = cam["width"]
        height = cam["height"]
        fps = dual_stream.measured_fps(cam)
        text = f"{width} x {height}  ·  RAW10  ·  {fps:.1f} fps"
        if cam["rotation"]:
            text += f"  ·  view turned {cam['rotation']}°"
        columns[name]["info"].set_text(text)
    recorders = active_recorders()
    if recorders:
        seconds = time.time() - recorders[0].started
        free = shutil.disk_usage(CAPTURES).free
        free_gb = free / 1e9
        status.set_text("Recording " + recording_text(recorders, seconds) + f"  ·  {free_gb:.0f} GB free")
        if free < LEAST_FREE:
            record_button.set_active(False)  # As if Record was pressed again, see toggle_record()
            if making:
                making["note"] = "  ·  STOPPED: the disk is almost full"
                show_recorded()
    elif making:
        show_recorded()
    return True  # Keep being called


for unfinished in recording.unfinished(CAPTURES):  # Recordings whose frames an earlier run did not finish compressing
    if recording.finish(unfinished) is not None:
        print(f"finishing {unfinished} in the background")
for camera_name in CAMERAS:
    add_column(camera_name)
# PWM LED row hidden for now. To bring it back, uncomment these four lines and the led_row line near the top.
# for led_name in pwm.CHANNELS:
#     add_led(led_name)
# led_row.pack_start(led_note, False, False, 0)
# led_note.set_text(pwm.unavailable() or "")
add_aligned()
add_light()
capture_button.connect("clicked", capture)
light_button.connect("clicked", capture_with_light)
record_button.connect("toggled", toggle_record)
reason = recording.unavailable()  # None if this machine can record
if reason:
    record_button.set_sensitive(False)
    record_button.set_tooltip_text(reason)
GLib.timeout_add(1000, update_info)
GLib.unix_signal_add(GLib.PRIORITY_DEFAULT, signal.SIGINT, Gtk.main_quit)  # Ctrl+C: like closing the window
window.connect("destroy", Gtk.main_quit)
window.show_all()
set_light_usable(False, "checking the power supply ...")
GLib.idle_add(start_psu)  # Once the window is drawn: the check takes a moment
Gtk.main()

stop_helpers()
stop_recording()  # Before the cameras close, so both recordings end at the same moment
for cam in cams.values():
    dual_stream.close(cam)
aligned["view"]["pipeline"].set_state(Gst.State.NULL)
pwm.close()  # LEDs off, after the last recorded frame
signal.signal(signal.SIGINT, signal.default_int_handler)  # The window is gone: Ctrl+C is Python's again
recording.wait_until_compressed()  # Without a GPU frames may still wait: stays until they are in, or Ctrl+C
