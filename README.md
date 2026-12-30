# PATH-Imaging
Repository for PATH Imaging Clinic Project 2026-2027

RAW10 capture from two cameras on a Raspberry Pi 5 / CM5: the TechNexion TEVS-AR0822-M (mono, "FL", CAM/DISP 0)
and the Vision Components IMX412C (colour, CAM/DISP 1).

| | |
|---|---|
| `camera_ui.py`, `dual_stream.py` | Live window for both cameras with size, frame rate, exposure, gain, capture and record |
| `align.py` | The aligned view's picture: the FL picture laid over the colour one, placed by a calibration and a distance, or by six sliders alone (`camera_ui.py`'s **Aligned view**) |
| `depth.py`, `depth_server.py` | The colour picture's depth map from UniDepthV2 on the Jetson's GPU, for the aligned view's **Surface shape** |
| `calibrate.py` | Makes that calibration from checkerboard picture pairs taken with **Capture** |
| `scripts/check_overlay.py` | Checks `calibrate.py` and the calibrated overlay on made-up pictures, without cameras |
| `pwm.py` | The two LED drivers' PWM lines (Pi only): on/off, frequency and duty cycle each, set from the LED row in `camera_ui.py` |
| `recording.py` | Lossless RAW10 video (`.j2ks`, JPEG 2000): records on the Jetson's GPU or, on the Pi, on the CPU (OpenJPH); reads recordings back; makes an `.mp4` to watch |
| `cameras/` | Capture code. The file name says which camera it is for: `imx412.py` IMX412C only (with our `Camera` class), `tevs.py` TEVS only, `shared*.py` both. See `cameras/__init__.py` |
| `scripts/capture_raw10.py` | Grab N IMX412C frames, save the last one (`.npy` + `.json`, `--png` preview) |
| `docs/vc-imx412-setup.md` | IMX412C driver and boot setup |
| `patches/`, `overlays/`, `scripts/*_camera_driver.sh` | TEVS driver build and install |

## Setup

### On the shared team Pi

The camera driver is already installed. In your worktree:

```bash
cd /opt/path/worktrees/<username>
git fetch && git merge origin/tian-dev
uv venv --system-site-packages --allow-existing
uv sync
```

No worktree yet? Run `bash /opt/path/worktrees/tian/scripts/setup_pi_user.sh <username> "Your Name" <github-email>` and add the SSH key it prints on GitHub.

If `id` doesn't list both `video` and `i2c`, run `sudo usermod -aG video,i2c $USER` and log out and back in.

### On your own Pi

```bash
sudo apt install git build-essential device-tree-compiler linux-headers-rpi-2712 v4l-utils \
  python3-gi gir1.2-gstreamer-1.0 gstreamer1.0-plugins-base gstreamer1.0-plugins-good \
  gstreamer1.0-plugins-bad gstreamer1.0-plugins-ugly
curl -LsSf https://astral.sh/uv/install.sh | sh && source $HOME/.local/bin/env
git clone -b tian-dev git@github.com:TheRealAniG/PATH-Imaging.git && cd PATH-Imaging
uv venv --system-site-packages && uv sync
sudo usermod -aG video,i2c $USER
bash scripts/build_camera_driver.sh && sudo bash scripts/install_camera_driver.sh
```

Connect the camera to **CAM/DISP 0**. In `/boot/firmware/config.txt`, set `camera_auto_detect=0`, add `dtoverlay=tevs-rpi22,cam0` at the end, and reboot.

**CAM/DISP 1 on the CM5 IO Board** ties the camera's reset line (connector pin 17) high through R8, so the camera never boots (`tevs ... bootup timeout`). Fix: fit both J6 jumpers, wire GPIO 4 (header pin 7) through 330 Ω to R8's pad on the connector side (not its 3.3 V side), and use `dtoverlay=tevs-rpi22,cam1` followed by `dtoverlay=tevs-cam1-reset`. That overlay (installed by the install script) gives the driver GPIO 4 as its reset line.

Rerun the build and install scripts after every kernel update.

For the IMX412C see `docs/vc-imx412-setup.md`.

## Run

```bash
uv run python camera_ui.py                        # both cameras live; Capture saves to ~/Desktop/PATH-captures
uv run python scripts/capture_raw10.py --png      # one IMX412C RAW10 frame from Python (see cameras/imx412.py)
```

Quit with Ctrl+C, not Ctrl+Z: a paused run keeps the camera busy.

Click a camera's video to turn its view 90° clockwise (again for 180°, 270°, back to 0°). Only the view turns:
captures, recordings and the `.mp4` stay as the sensor delivers them.

## LEDs

The row under the cameras in `camera_ui.py` drives the two LED drivers' PWM inputs from the Pi's hardware PWM: a tick
box, the frequency (250 Hz at start) and the duty cycle for each. The LEDs start off and go off when the window closes.

| | GPIO | Header pin |
|---|---|---|
| LED 1 | 12 | 32 |
| LED 2 | 13 | 33 |

Once: add `dtoverlay=pwm-2chan,pin=12,func=4,pin2=13,func2=4` at the end of `/boot/firmware/config.txt`, run
`sudo usermod -aG gpio $USER`, and reboot. Until then the row is greyed out and says what is missing.
`uv run python pwm.py 250 50` runs both LEDs without the window.

Set each camera's exposure to a whole number of PWM periods (at 250 Hz: a multiple of 4000 µs), so every row of every
frame sees the same share of on-time. Otherwise the picture shows bands or flickers.

## Aligned view

**Aligned view** in `camera_ui.py` opens a second window with the FL picture laid over the colour one, half
see-through, and six sliders that move the FL picture: X and Y offset, roll, pitch, yaw and scale. Arrow keys move the
slider last clicked by one step; **Reset** puts all six back. It is only a view: captures and recordings are not
changed, the sliders start over at every run, and the two pictures it pairs can be a frame apart, since the cameras
are not synchronised.

Placed like that, the FL picture is stretched to the colour picture's shape, which the sliders cannot undo. With a
calibration it is placed by the cameras' geometry instead. The line under the picture says which of the two is on.

### Calibrated

1. Lock focus and aperture, pick the camera sizes the view will run at, and take 15 to 20 checkerboard pairs with
   **Capture**. Each time the whole board must be in both pictures, held still on a stand: tilted up to about 30°,
   in every part of the FL picture, a little nearer and farther than the working distance.
2. Light it with a halogen lamp and leave the LEDs off: through the FL camera's 825/22 nm filter the white and red
   LEDs are almost black. Print the board on a laser printer (toner stays black in the near infrared, many inkjet
   inks do not), on matte paper glued flat to something stiff, and measure a square with a caliper.
3. Run `calibrate.py` with the board's inner corners and the square's side in mm:

```bash
uv run python calibrate.py --board 9x6 --square 7.0 '2027-01-15_*'   # 10 x 7 squares of 7.0 mm, that day's captures
```

It says for every pair whether the board was found in both pictures, lists each pair's error and marks the high
ones, and writes `~/Desktop/PATH-captures/calibration.json`. If the error of the whole calibration is above 1 px it
saves nothing and says which pair to leave out first (`--skip`). The top of `calibrate.py` has the details.

The next time **Aligned view** opens it reads that file. **Distance mm** (450 at start) is how far the plane the two
pictures are matched on is from the FL camera's centre of projection, which lies inside the lens: things on that
plane line up, things nearer or farther are shifted sideways. The six other sliders then fine-tune. The calibration
only holds for the camera sizes it was made at; at other sizes, or without the file, the view goes back to the six
sliders alone and the Distance slider is greyed out. Redo it after any change to focus, a lens or the mount.

**Automatic distance** moves the Distance slider by itself, up to about three times a second on the Jetson, to where the
two pictures match best. Both cameras must see the same things, so it needs light the FL camera sees, such as a halogen
lamp; in dim light it averages the FL frames. When nothing matches clearly, a glow on black for example, it keeps the
last distance and the line under the picture says TOO LITTLE TO MATCH.

While it is on, it also looks every few seconds for a turn of the cameras against each other since the calibration (up
and down by up to 6°, around by up to 14°) and corrects it; the line under the picture says by how much. A turn
sideways looks almost the same as another distance, so it is not told apart from one.

Tried on the prototype only **without** the 825/22 nm filter (2026-12-29), on the checkerboard. With the filter on and
only dye glowing, the two pictures share nothing to match, so in surgery it does not work like this yet.

**Surface shape (UniDepth)** lays the FL picture over the shape a neural network sees in the colour picture instead of
over a flat plane; Distance still sets how far away its middle is. **Show depth** shows that shape. Jetson only, and it
needs files that are not in this repo (the top of `depth.py` says which); without them the box is greyed out. UniDepth is
licensed CC BY-NC 4.0: not for commercial use.

The views start upright: both cameras are mounted upside down (`MOUNTED` in `cameras/imx412.py` and `cameras/tevs.py`).
If `~/Desktop/PATH-captures/fl_flat.npy` exists, the FL live view and Capture's `.png` are divided by it, to take out the
shadows of dirt near the sensor. Raw files are never changed by it. Delete it once the camera is cleaned.

`uv run python scripts/check_overlay.py` tests all of this on made-up pictures, without cameras (about a minute).

## Record

**Record** in `camera_ui.py` saves every frame of both cameras until it is pressed again, as lossless `.j2ks` files under
`~/Desktop/PATH-captures/<sensor>/<time>/`, and right after makes an `.mp4` of the live view beside each one, to watch.
`python recording.py file.j2ks` says what is in a recording and how many frames are missing; `recording.py`'s first
lines show how to read the frames in Python.

- **Jetson**: the GPU compresses the frames as they come. Both cameras at 24 fps, colour at full size, lose no frames
  (measured).
- **Pi**: the CPU compresses (OpenJPH, installed by `uv sync`), slower than the cameras send. So every frame is first
  stored raw in `<name>.frames/` beside the recording (packed to 10 bits a pixel, written straight to the disk), and
  background threads compress the stored frames into the `.j2ks`: while recording as far as the cores allow, and with
  all cores after Stop. Not yet run on a Pi; measured on the Jetson with its GPU switched off, both cameras at 24 fps:
  - Both at 1920x1080, 60 s: no frame lost. 77 % of the frames were compressed at Stop, the rest 23 s later. About
    2 GB per recorded minute wait on the disk.
  - Colour at full size, 20 s: 0, 0 and 1 colour frame skipped in three runs. At Stop 82 % of the FL frames and 16 %
    of the colour frames were compressed; the rest took 50 to 60 s. About 20 GB per recorded minute wait on the disk,
    which has to take 430 MB/s.
  - Compressing gives way to recording: fewer threads while a recording runs, and none for 10 s after a camera
    skipped a frame or while frames pile up in memory.
  - The status line shows the frames still waiting, counts them down after Stop, and shows the free disk space;
    recording stops by itself when less than 10 GB is free. Closing the window waits for the waiting frames.
    After Ctrl+C or a power loss, `python recording.py file.j2ks --finish` compresses the rest; so does the next
    start of `camera_ui.py`.
  - For full size, test the disk first:
    `dd if=/dev/zero of=~/Desktop/speed.bin bs=1M count=30000 oflag=direct status=progress`, then delete the file.
    Under about 450 MB/s on a Pi 5 NVMe, `dtparam=pciex1_gen=3` in `/boot/firmware/config.txt` may help; otherwise
    record colour smaller or slower. Frames the disk cannot take are counted as dropped in the status line.
- The `.mp4` needs GStreamer's `x264enc` and `h264parse` (`gstreamer1.0-plugins-ugly`, `-bad`). Without them the
  recording is still saved and the status line says why there is no `.mp4`.
