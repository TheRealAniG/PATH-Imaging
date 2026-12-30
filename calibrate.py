"""Calibrate the two cameras against each other from checkerboard pictures, for the aligned view (align.py).

Reads picture pairs that camera_ui.py's Capture saved (one press saves both cameras under the same time), finds the
board in each, and writes ~/Desktop/PATH-captures/calibration.json: each camera's matrix K and lens distortion, the
rotation R and offset t (mm) between them (X_color = R X_fl + t), the picture sizes, and the reprojection error.
camera_ui.py reads the file each time the Aligned view opens.

    uv run python calibrate.py --board 9x6 --square 7.0                    # every capture there is
    uv run python calibrate.py --board 9x6 --square 7.0 '2027-01-15_*'     # only that day's
    uv run python calibrate.py --board 9x6 --square 7.0 --skip 2027-01-15_10-42-07   # leave a bad pair out

--board: the board's INNER corners, across x down: where four squares meet, so one less than the squares each way
(10 x 7 squares is 9x6). The two numbers must differ. --square: one square's side in mm, measured on the print with
a caliper, since printers scale. Runs anywhere the pictures are (no cameras needed), e.g. with --captures FOLDER.

Every pair gets a line: used, or left out and why (board not found in the FL or the colour picture, another size,
unreadable). After solving, each pair's error is listed and the ones above HIGH_ERROR are marked. If the error of
the whole calibration is above HIGH_ERROR nothing is saved (--force saves it anyway) and the exit status is 1.

Taking the pictures:
- 15 to 20 pairs with Capture, at the camera sizes the aligned view will run at: the calibration only holds for
  those sizes, and align.py refuses others. The click-to-turn view rotation does not matter, captures are not turned.
- The whole board must be inside BOTH pictures every time. The FL camera sees the smaller area.
- Vary it: tilt the board up to about 30 degrees each way, put it in every part of the picture including the
  corners, and move it nearer and farther around the working distance while it stays in focus. Boards that all
  face the cameras squarely at one distance cannot separate focal length from distance.
- Hold the board still on a stand, not by hand: the cameras are not synchronised, so the two pictures of a pair
  can be a frame apart.
- Light: the FL camera looks through its 825/22 nm filter, where the white and the red LEDs are almost black. Use a
  halogen lamp (it is bright in the near infrared) and leave the LEDs off. Print the board on a laser printer:
  toner stays black in the near infrared, many inkjet inks turn see-through there. Matte paper, glued flat on
  something stiff. Set each camera's exposure so the white squares are bright but not clipped.
- Lock focus and aperture first. Changing focus, a lens or the mount changes K, R or t: calibrate again.
"""
import argparse
import fnmatch
import json
from pathlib import Path
import sys
import time

import cv2
import numpy as np

import align
from cameras import CAMERAS, imx412, tevs

HIGH_ERROR = 1.0  # Pixels of the full-size pictures. A good calibration is well under this; above it, it is not saved
FEWEST_PAIRS = 6  # Below this many usable pairs there is no calibrating; 15 to 20 is what to aim for
LENS_MODEL = cv2.CALIB_ZERO_TANGENT_DIST | cv2.CALIB_FIX_K3  # Only k1 and k2 are fitted: both lenses see a narrow angle, where more terms fit noise
FIND = cv2.CALIB_CB_NORMALIZE_IMAGE | cv2.CALIB_CB_EXHAUSTIVE | cv2.CALIB_CB_ACCURACY
FIND_WIDTH = 2000  # A wider picture is searched at a whole fraction of its size (full size takes 8 s for the colour camera), the corners then sharpened at full size
NAMES = (tevs.NAME, imx412.NAME)  # FL first: R and t go from it to the colour camera


def read_picture(folder, name):
    """One capture folder's picture as 8-bit grey at full size: (picture, None), or (None, why not). Takes the .png;
    with none there, the .raw, made into the same picture (its size is at the start of its name, like 1920x1080_)."""
    files = sorted(folder.glob("*.png")) or sorted(folder.glob("*.raw"))
    if len(files) != 1:
        return None, f"{len(files)} pictures in {folder}, expected 1"
    file = files[0]
    if file.suffix == ".png":
        picture = cv2.imread(str(file), cv2.IMREAD_UNCHANGED)
        if picture is None:
            return None, f"cannot read {file.name}"
    else:
        try:
            width, height = (int(number) for number in file.name.split("_")[0].split("x"))
        except ValueError:
            return None, f"no size in the name of {file.name}"
        values = np.fromfile(file, np.uint16)  # 10-bit values, as Capture saved them
        if values.size != width * height:
            return None, f"{file.name} does not hold {width} x {height} pixels"
        picture = CAMERAS[name].picture(values.reshape(height, width) << 6)  # As the .png would be
    if picture.ndim == 3:
        picture = cv2.cvtColor(picture, cv2.COLOR_BGR2GRAY)
    if picture.dtype == np.uint16:
        picture = (picture >> 8).astype(np.uint8)
    return picture, None


def find_board(picture, board):  # The board's inner corners in the picture, row by row: (count, 2), or None if not found
    shrink = -(-picture.shape[1] // FIND_WIDTH)  # Rounded up
    if shrink == 1:
        found, corners = cv2.findChessboardCornersSB(picture, board, flags=FIND)
        return corners.reshape(-1, 2) if found else None
    small = cv2.resize(picture, None, fx=1 / shrink, fy=1 / shrink, interpolation=cv2.INTER_AREA)
    found, corners = cv2.findChessboardCornersSB(small, board, flags=FIND)
    if not found:
        return None
    corners = (corners + 0.5) * shrink - 0.5  # A small pixel's centre, in the full picture
    reach = 2 * shrink + 3  # Pixels each way that a corner is looked for in
    until = (cv2.TERM_CRITERIA_EPS + cv2.TERM_CRITERIA_MAX_ITER, 40, 0.01)
    return cv2.cornerSubPix(picture, corners, (reach, reach), (-1, -1), until).reshape(-1, 2)


def fit(here, there):  # The rotation and offset that take the points here onto the points there (both (count, 3)), as closely as possible
    centre_here = here.mean(axis=0)
    centre_there = there.mean(axis=0)
    u, s, vt = np.linalg.svd((there - centre_there).T @ (here - centre_here))
    turn = u @ np.diag([1, 1, np.linalg.det(u @ vt)]) @ vt  # The det keeps it a rotation, never a mirror
    return turn, centre_there - turn @ centre_here


def reversed_pairs(seen):
    """Which pairs have the colour picture's corners in the opposite order to the FL picture's. A checkerboard looks
    the same turned half around, so the finder may start from either end, and the two pictures of a pair must agree.
    seen: by camera name, per pair, the board's corners in that camera's frame in mm, (count, 3). The cameras are
    fixed to each other, so one rotation and offset must take every pair's FL corners to its colour corners: each
    pair, in either order, proposes one, and the proposal the most pairs agree with says which order each pair has."""
    count = len(seen[tevs.NAME])
    best = None
    for pair in range(count):
        for colour in (seen[imx412.NAME][pair], seen[imx412.NAME][pair][::-1]):
            turn, offset = fit(seen[tevs.NAME][pair], colour)
            apart = np.empty((count, 2))  # Per pair: how far this proposal leaves its corners apart, as found and reversed (mm)
            for other in range(count):
                moved = seen[tevs.NAME][other] @ turn.T + offset
                same = seen[imx412.NAME][other]
                apart[other] = [np.sqrt(((moved - same) ** 2).sum(axis=1).mean()),
                                np.sqrt(((moved - same[::-1]) ** 2).sum(axis=1).mean())]
            score = np.median(apart.min(axis=1))
            if best is None or score < best[0]:
                best = (score, apart[:, 1] < apart[:, 0])
    return best[1]


def calibrate(corners, sizes, board, square):
    """corners: by camera name, per pair, the board's corners in the picture. sizes: by camera name, the pictures'
    (width, height). Returns what goes into the file, by the names align.load() reads, and each pair's error by
    camera name."""
    columns, rows = board
    flat = np.zeros((columns * rows, 3), np.float32)  # The corners on the board, in mm, in the finder's order
    flat[:, :2] = np.mgrid[0:columns, 0:rows].T.reshape(-1, 2) * square
    count = len(corners[tevs.NAME])
    on_board = [flat] * count

    result = {}
    seen = {}
    for name in NAMES:  # Each camera on its own first: its K and distortion, and where the board was each time
        error, matrix, distortion, turns, offsets = cv2.calibrateCamera(on_board, corners[name], sizes[name], None, None, flags=LENS_MODEL)
        result[name] = {"size": list(sizes[name]), "matrix": matrix.tolist(), "distortion": distortion.reshape(-1)[:5].tolist(),
                        "error_px": error}
        seen[name] = [flat @ cv2.Rodrigues(turn)[0].T + offset.reshape(3) for turn, offset in zip(turns, offsets)]

    colour_corners = list(corners[imx412.NAME])
    turned = reversed_pairs(seen)
    for pair in np.flatnonzero(turned):
        colour_corners[pair] = colour_corners[pair][::-1].copy()

    solved = cv2.stereoCalibrateExtended(  # Camera 1 is the FL camera: X_color = R X_fl + t
        on_board, corners[tevs.NAME], colour_corners,
        np.array(result[tevs.NAME]["matrix"]), np.array(result[tevs.NAME]["distortion"]),
        np.array(result[imx412.NAME]["matrix"]), np.array(result[imx412.NAME]["distortion"]),
        sizes[tevs.NAME], None, None, flags=cv2.CALIB_FIX_INTRINSIC)
    error, turn, offset, pair_errors = solved[0], solved[5], solved[6], solved[-1]  # The last: older OpenCV returns fewer in between
    result.update(R=turn.tolist(), t_mm=offset.reshape(3).tolist(), error_px=error, corner_order_reversed=int(turned.sum()))
    return result, {name: pair_errors[:, index] for index, name in enumerate(NAMES)}


def spread(corners, size):  # How much of the picture's width and height all the boards' corners together span, in percent
    every = np.vstack(corners)
    low = every.min(axis=0)
    high = every.max(axis=0)
    return 100 * (high[0] - low[0]) / size[0], 100 * (high[1] - low[1]) / size[1]


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("times", nargs="*", default=["*"], help="capture times to use, like 2027-01-15_10-42-07 or '2027-01-15_*' (default: all)")
    parser.add_argument("--board", required=True, help="inner corners across x down, like 9x6")
    parser.add_argument("--square", required=True, type=float, help="side of one square in mm")
    parser.add_argument("--captures", type=Path, default=align.CALIBRATION.parent, help="where Capture saved: holds <sensor>/<time>/")
    parser.add_argument("--skip", nargs="+", default=[], help="capture times to leave out")
    parser.add_argument("--out", type=Path, default=align.CALIBRATION, help="the file to write")
    parser.add_argument("--force", action="store_true", help="save even when the error is high")
    args = parser.parse_args()
    try:
        columns, rows = (int(number) for number in args.board.lower().split("x"))
    except ValueError:
        sys.exit("--board: inner corners across x down, like 9x6")
    if columns == rows or min(columns, rows) < 3:
        sys.exit("--board: the two numbers must differ and be at least 3. On a square board the corners' order cannot be told")
    if args.square <= 0:
        sys.exit("--square: one square's side in mm")

    folders = {name: args.captures / CAMERAS[name].SENSOR for name in NAMES}
    stamps = set()
    for folder in folders.values():
        for path in folder.glob("*"):  # Nothing, if the folder is not there
            wanted = any(fnmatch.fnmatch(path.name, pattern) for pattern in args.times)
            skipped = any(fnmatch.fnmatch(path.name, pattern) for pattern in args.skip)
            if path.is_dir() and wanted and not skipped:
                stamps.add(path.name)
    if not stamps:
        sys.exit(f"no captures matching {' '.join(args.times)} under {' or '.join(str(folder) for folder in folders.values())}")

    corners = {name: [] for name in NAMES}
    sizes = {}  # By camera name: (width, height) of the first usable pair's pictures. The others must match
    used = []  # The times of the pairs calibrated with
    left_out = {}  # By time: why that pair is not
    for stamp in sorted(stamps):
        found = {}
        why = None
        for name in NAMES:
            sensor = CAMERAS[name].SENSOR
            if not (folders[name] / stamp).is_dir():
                why = f"no {sensor} picture: not a pair"
                break
            picture, why = read_picture(folders[name] / stamp, name)
            if picture is None:
                break
            size = (picture.shape[1], picture.shape[0])
            if sizes.get(name, size) != size:
                why = f"{sensor} picture is {size[0]} x {size[1]}, the others are {sizes[name][0]} x {sizes[name][1]}"
                break
            found[name] = (find_board(picture, (columns, rows)), size)
            if found[name][0] is None:
                why = f"BOARD NOT FOUND in the {sensor} picture"
                break
        if why:
            left_out[stamp] = why
            print(f"{stamp}: left out, {why}", flush=True)
            continue
        for name in NAMES:
            corners[name].append(found[name][0])
            sizes[name] = found[name][1]
        used.append(stamp)
        print(f"{stamp}: board found in both", flush=True)
    print(f"{len(used)} of {len(stamps)} pairs usable")
    if len(used) < FEWEST_PAIRS:
        sys.exit(f"NOT CALIBRATED: needs at least {FEWEST_PAIRS} usable pairs, better 15 to 20")

    result, pair_errors = calibrate(corners, sizes, (columns, rows), args.square)

    print("\nError per pair, in pixels of each camera's picture:")
    high_pairs = []
    for index, stamp in enumerate(used):
        line = f"  {stamp}: "
        line += ", ".join(f"{CAMERAS[name].SENSOR} {pair_errors[name][index]:.2f}" for name in NAMES)
        if max(pair_errors[name][index] for name in NAMES) > HIGH_ERROR:
            line += "   <- HIGH"
            high_pairs.append(stamp)
        print(line)
    print()
    for name in NAMES:
        camera = result[name]
        matrix = camera["matrix"]
        k1, k2 = camera["distortion"][:2]
        across, down = spread(corners[name], sizes[name])
        print(f"{CAMERAS[name].SENSOR} {sizes[name][0]} x {sizes[name][1]}: focal length {matrix[0][0]:.0f} x {matrix[1][1]:.0f} px, "
              f"centre ({matrix[0][2]:.0f}, {matrix[1][2]:.0f}), k1 {k1:.3f}, k2 {k2:.3f}, error {camera['error_px']:.2f} px, "
              f"corners span {across:.0f} % of the width and {down:.0f} % of the height")
        if name == tevs.NAME and min(across, down) < 60:  # The colour camera sees more than the FL camera, so its edges stay empty and do not matter
            print("  WARNING: the boards leave much of the FL picture uncovered, so its distortion is a guess out there. Take pairs nearer its edges")
    angle = np.degrees(np.linalg.norm(cv2.Rodrigues(np.array(result["R"]))[0]))
    x, y, z = result["t_mm"]
    apart = np.linalg.norm(result["t_mm"])
    print(f"Colour camera from the FL camera: turned {angle:.2f} degrees, offset ({x:.1f}, {y:.1f}, {z:.1f}) mm = {apart:.1f} mm apart."
          " Compare that with the spacing of the lenses")
    if result["corner_order_reversed"]:
        print(f"({result['corner_order_reversed']} pairs had the colour picture's corners in the opposite order to the FL picture's: put right)")
    if len(used) < 15:
        print(f"WARNING: only {len(used)} pairs. 15 to 20 give a calibration to trust")
    if high_pairs:
        worst = used[int(np.argmax(np.maximum(pair_errors[tevs.NAME], pair_errors[imx412.NAME])))]
        print(f"WARNING: {len(high_pairs)} pairs have a HIGH error (blurred, moved between the two pictures, or a bent board?). "
              f"One bad pair raises the others' too, so look at the worst first and run again without it: --skip {worst}")
    error = result["error_px"]
    print(f"Reprojection error of the calibration: {error:.2f} px")

    result.update(made=time.strftime("%Y-%m-%dT%H:%M:%S"), board=[columns, rows], square_mm=args.square, pairs=used,
                  left_out=left_out,
                  pair_errors_px={stamp: [float(pair_errors[name][index]) for name in NAMES] for index, stamp in enumerate(used)})
    if error > HIGH_ERROR and not args.force:
        sys.exit(f"ERROR HIGH (above {HIGH_ERROR} px): NOT SAVED. Leave the bad pairs out or take new ones; --force saves it anyway")
    if error > HIGH_ERROR:
        print(f"ERROR HIGH (above {HIGH_ERROR} px): saved because of --force, do not trust it")
    args.out.parent.mkdir(parents=True, exist_ok=True)
    args.out.write_text(json.dumps(result, indent=1))
    print(f"saved {args.out}")
