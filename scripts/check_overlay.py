#!/usr/bin/env python3
"""Check calibrate.py and align.py's calibrated overlay without cameras, on made-up pictures.

Two made-up cameras with a known K, distortion, R and t photograph a checkerboard 18 times; the pictures are saved
the way camera_ui.py's Capture saves them (one pair as .raw only, one pair with no board in the FL picture). Then:
  1. calibrate.py runs on them and must get the cameras back, and report the pair without a board.
  2. With one more pair whose board moved between its two pictures, it must mark that pair HIGH and save nothing.
  3. Corner lists given in reversed order for some pairs must not change the result.
  4. A plane of dots is photographed at 300, 450 and 600 mm and laid over through the previews with align.overlay():
     at the right Distance the dots must coincide, at a wrong one they must be off by the shift the geometry predicts.
The cameras here are invented (focal lengths, a 32 mm spacing): this checks the code and the maths, not the prototype.

Run from the repo root:  uv run python scripts/check_overlay.py [--keep FOLDER]   (--keep: leave the pictures there)
"""
import argparse
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

import cv2
import numpy as np

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))  # Repo root, so `cameras`, `align` and `calibrate` import without installing
import align  # noqa: E402
import calibrate  # noqa: E402
from cameras import CAMERAS, imx412, shared, tevs  # noqa: E402

FL, COLOUR = tevs.NAME, imx412.NAME
TRUE = {  # The made-up cameras, in the form align.load() returns
    FL: {"size": (1920, 1080), "matrix": np.array([[6250., 0, 975], [0, 6240, 528], [0, 0, 1]]),
         "distortion": np.array([-0.12, 0.30, 0, 0, 0])},
    COLOUR: {"size": (4032, 3040), "matrix": np.array([[10320., 0, 2030], [0, 10335, 1505], [0, 0, 1]]),
             "distortion": np.array([-0.09, 0.20, 0, 0, 0])},
    "R": cv2.Rodrigues(np.radians([0.8, -1.5, 0.6]))[0], "t": np.array([32., -1.5, 4.]), "error": 0, "file": "the truth",
}
BOARD, SQUARE = (9, 6), 6.0  # Inner corners, mm
TEXEL = 0.02  # mm per pixel of the drawn board and dots
FILES = {FL: "1920x1080_24fps_4000us_1x", COLOUR: "4032x3040_24fps_30000us_1x"}  # As camera_ui.file_path() names them
rng = np.random.default_rng(1)
_rays = {}
failed = []


def check(what, good):
    print(("  ok    " if good else "  FAIL  ") + what)
    if not good:
        failed.append(what)


def rays(name):  # For every pixel of that camera: the direction it looks in, lens distortion taken out. (x, y) at z = 1
    if name not in _rays:
        width, height = TRUE[name]["size"]
        across, down = np.meshgrid(np.arange(width, dtype=np.float32), np.arange(height, dtype=np.float32))
        points = np.stack([across.ravel(), down.ravel()], axis=1).reshape(-1, 1, 2)
        _rays[name] = cv2.undistortPoints(points, TRUE[name]["matrix"], TRUE[name]["distortion"]).reshape(-1, 2).T
    return _rays[name]


def render(name, texture, turn, offset, around):
    """The camera's picture (0-1) of a flat drawing. Its point (u, v) mm is at turn @ (u, v, 0) + offset in the FL
    camera's frame. around: the brightness beside the drawing. A little blur and noise, like a real picture."""
    if name == COLOUR:
        turn, offset = TRUE["R"] @ turn, TRUE["R"] @ offset + TRUE["t"]
    width, height = TRUE[name]["size"]
    x, y = rays(name)
    back = np.linalg.inv(np.column_stack([turn[:, 0], turn[:, 1], offset])).astype(np.float32)  # Direction -> (u, v, 1) x depth
    depth = back[2, 0] * x + back[2, 1] * y + back[2, 2]
    u = ((back[0, 0] * x + back[0, 1] * y + back[0, 2]) / depth / TEXEL).reshape(height, width)
    v = ((back[1, 0] * x + back[1, 1] * y + back[1, 2]) / depth / TEXEL).reshape(height, width)
    picture = cv2.remap(texture, u, v, cv2.INTER_LINEAR, borderValue=around)
    picture = cv2.GaussianBlur(picture, (0, 0), 1.2)
    picture += rng.normal(0, 0.01, picture.shape).astype(np.float32)
    return np.clip(picture, 0, 1)


def frame(picture):  # As the camera delivers it: 10 bits at the top of 16. The scene is grey, so the Bayer pixels all see the same
    return np.round(picture * 1023).astype(np.uint16) << 6


def project(name, points):  # Where the camera draws points given in the FL camera's frame: (count, 2) pixels of its full frame
    if name == COLOUR:
        points = points @ TRUE["R"].T + TRUE["t"]
    return cv2.projectPoints(points, np.zeros(3), np.zeros(3), TRUE[name]["matrix"], TRUE[name]["distortion"])[0].reshape(-1, 2)


def board_texture():  # The printed sheet: the board with a white margin. Returns it and where its first inner corner is (mm)
    margin = 8
    squares = np.indices((BOARD[1] + 1, BOARD[0] + 1)).sum(axis=0) % 2  # 0 and 1 in turn
    cells = round(SQUARE / TEXEL)
    sheet = np.kron(squares, np.ones((cells, cells))).astype(np.float32) * 0.85 + 0.05
    sheet = cv2.copyMakeBorder(sheet, *[round(margin / TEXEL)] * 4, cv2.BORDER_CONSTANT, value=0.9)
    return sheet, margin + SQUARE


def board_poses(count):  # Boards tilted, turned and moved about, each wholly inside both pictures
    width = (BOARD[0] + 1) * SQUARE
    height = (BOARD[1] + 1) * SQUARE
    outline = np.array([[0, 0, 0], [width, 0, 0], [width, height, 0], [0, height, 0]]) - [width / 2, height / 2, 0]
    poses = []
    while len(poses) < count:
        tilt = np.radians([rng.uniform(-28, 28), rng.uniform(-28, 28), rng.uniform(-20, 20)])
        turn = cv2.Rodrigues(tilt)[0]
        centre = np.array([rng.uniform(-45, 45), rng.uniform(-25, 25), rng.uniform(380, 540)])
        inside = True
        for name in (FL, COLOUR):
            drawn = project(name, outline @ turn.T + centre)
            edge = 0.03 * TRUE[name]["size"][0]
            inside &= bool((drawn > edge).all() and (drawn < np.array(TRUE[name]["size"]) - edge).all())
        if inside:
            poses.append((turn, centre - turn @ [width / 2 + 8, height / 2 + 8, 0]))  # Offset of the sheet's corner
    return poses


def save_pair(folder, stamp, pictures, raw_only=False):  # Like camera_ui.save()
    for name, picture in pictures.items():
        path = folder / CAMERAS[name].SENSOR / stamp / FILES[name]
        path.parent.mkdir(parents=True)
        if raw_only:
            (frame(picture) >> 6).tofile(str(path) + ".raw")
        else:
            cv2.imwrite(str(path) + ".png", CAMERAS[name].picture(frame(picture)))


def run_calibrate(folder, *more):
    command = [sys.executable, str(ROOT / "calibrate.py"), "--board", f"{BOARD[0]}x{BOARD[1]}", "--square", str(SQUARE),
               "--captures", str(folder), "--out", str(folder / "calibration.json"), *more]
    done = subprocess.run(command, capture_output=True, text=True)
    print("    | " + (done.stdout + done.stderr).strip().replace("\n", "\n    | "))
    return done


def dots_texture():  # 5 x 3 bright dots, 16 mm apart, on black. Returns it, the dots' centres (mm) and the drawing's centre
    spacing, radius, size = 16, 2.5, (100, 64)
    texture = np.full((round(size[1] / TEXEL), round(size[0] / TEXEL)), 0.03, np.float32)
    centres = []
    for row in range(3):
        for column in range(5):
            centre = (size[0] / 2 + (column - 2) * spacing, size[1] / 2 + (row - 1) * spacing)
            cv2.circle(texture, (round(centre[0] / TEXEL), round(centre[1] / TEXEL)), round(radius / TEXEL), 0.9, -1)
            centres.append(centre)
    return texture, np.array(centres), np.array(size) / 2


def dot_centres(grey):  # The centres of the bright dots in a picture, those cut by its edge left out: (count, 2)
    mask = (grey > grey.max() / 2).astype(np.uint8)
    count, labels, stats, centres = cv2.connectedComponentsWithStats(mask)
    kept = []
    for index in range(1, count):
        left, top, width, height, area = stats[index]
        if area > 30 and left > 0 and top > 0 and left + width < grey.shape[1] and top + height < grey.shape[0]:
            kept.append(centres[index])
    return np.array(kept)


def previews(texture, middle, distance):
    """Both cameras' previews of the dots on a plane facing the FL camera at that distance, made by the cameras' own
    preview(), and by camera name where the preview's pixels lie in the frame."""
    offset = np.array([4 - middle[0], -2 - middle[1], distance])  # A little off the FL camera's axis
    shown = {}
    pixels = {}
    for name in (FL, COLOUR):
        step = max(1, TRUE[name]["size"][0] // 1280)  # As dual_stream.start() picks it
        shown[name] = CAMERAS[name].preview(frame(render(name, texture, np.eye(3), offset, 0.03)), step)
        pixels[name] = CAMERAS[name].preview_pixel(step)
    return shown, pixels, offset


def laid_over(shown, pixels, calibration, values):  # (dots of the FL picture as overlay() places them) - (the colour picture's dots), per dot
    black = np.zeros_like(shown[COLOUR])
    placed = dot_centres(align.overlay(black, shown[FL], values, calibration, pixels)[:, :, 0])
    colour = dot_centres(shown[COLOUR].max(axis=2))
    off = []
    for dot in placed:
        apart = colour - dot
        off.append(-apart[np.argmin((apart ** 2).sum(axis=1))])
    return np.array(off)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--keep", type=Path, help="leave the made-up pictures and the overlays in this folder")
    args = parser.parse_args()
    folder = args.keep or Path(tempfile.mkdtemp(prefix="check_overlay_"))
    if args.keep and folder.exists() and any(folder.iterdir()):
        sys.exit(f"{folder} is not empty")
    start = {name: slider[4] for name, slider in align.SLIDERS.items()}

    print("Making 20 picture pairs ...")
    sheet, corner = board_texture()
    for index, (turn, offset) in enumerate(board_poses(18)):
        pictures = {name: render(name, sheet, turn, offset, 0.3) for name in (FL, COLOUR)}
        save_pair(folder, f"2027-01-15_10-00-{index:02}", pictures, raw_only=index == 5)
    blank = {FL: np.full((1080, 1920), 0.3, np.float32), COLOUR: pictures[COLOUR]}
    save_pair(folder, "2027-01-15_10-30-00", blank)  # No board in the FL picture
    moved = {FL: pictures[FL], COLOUR: np.roll(pictures[COLOUR], 60, axis=1)}
    save_pair(folder, "2027-01-15_11-00-00", moved)  # The board moved between the two pictures

    print("\n1. calibrate.py on the 18 good pairs and the one without a board")
    done = run_calibrate(folder, "2027-01-15_10-*")
    check("exit status 0 and the file saved", done.returncode == 0 and (folder / "calibration.json").exists())
    check("the pair without a board is reported", "2027-01-15_10-30-00: left out, BOARD NOT FOUND in the TEVS-AR0822-M picture" in done.stdout)
    check("18 of 19 pairs used, the .raw pair among them", "18 of 19 pairs usable" in done.stdout)
    found = align.load(folder / "calibration.json")
    for name in (FL, COLOUR):
        focal = abs(found[name]["matrix"][0, 0] / TRUE[name]["matrix"][0, 0] - 1) * 100
        centre = np.abs(found[name]["matrix"][:2, 2] - TRUE[name]["matrix"][:2, 2]).max()
        print(f"    {name}: focal length off by {focal:.2f} %, centre by {centre:.1f} px, "
              f"k1 {found[name]['distortion'][0]:.3f} (true {TRUE[name]['distortion'][0]}), size {found[name]['size']}")
        check(f"{name}: size kept, focal length within 2 %", found[name]["size"] == TRUE[name]["size"] and focal < 2)
    angle = np.degrees(np.linalg.norm(cv2.Rodrigues(found["R"] @ TRUE["R"].T)[0]))
    apart = np.linalg.norm(found["t"] - TRUE["t"])
    print(f"    R off by {angle:.3f} degrees, t by {apart:.2f} mm: {found['t'].round(2)} (true {TRUE['t']})")
    check("R within 0.2 degrees, t within 2 mm", angle < 0.2 and apart < 2)
    check(f"reprojection error {found['error']:.2f} px is low", found["error"] < 0.5)

    print("\n2. With the pair whose board moved")
    kept = (folder / "calibration.json").read_text()
    done = run_calibrate(folder)
    check("that pair is marked HIGH and named as the worst", "--skip 2027-01-15_11-00-00" in done.stdout and "<- HIGH" in done.stdout)
    check("exit status 1, NOT SAVED, the good file untouched",
          done.returncode == 1 and "NOT SAVED" in done.stderr and (folder / "calibration.json").read_text() == kept)

    print("\n3. Exact corners, the colour picture's order reversed in every third pair")
    flat = np.zeros((BOARD[0] * BOARD[1], 3))
    flat[:, :2] = np.mgrid[0:BOARD[0], 0:BOARD[1]].T.reshape(-1, 2) * SQUARE
    corners = {FL: [], COLOUR: []}
    for index, (turn, offset) in enumerate(board_poses(12)):
        points = (flat + [corner, corner, 0]) @ turn.T + offset
        corners[FL].append(project(FL, points).astype(np.float32))
        corners[COLOUR].append(project(COLOUR, points)[::1 if index % 3 else -1].astype(np.float32))
    result, pair_errors = calibrate.calibrate(corners, {name: TRUE[name]["size"] for name in (FL, COLOUR)}, BOARD, SQUARE)
    angle = np.degrees(np.linalg.norm(cv2.Rodrigues(np.array(result["R"]) @ TRUE["R"].T)[0]))
    apart = np.linalg.norm(np.array(result["t_mm"]) - TRUE["t"])
    print(f"    {result['corner_order_reversed']} pairs put right, R off by {angle:.4f} degrees, t by {apart:.3f} mm, error {result['error_px']:.3f} px")
    check("the 4 reversed pairs are put right and R, t come back", result["corner_order_reversed"] == 4 and angle < 0.05 and apart < 0.5)

    print("\n4. The overlay, through the previews")
    x = rng.uniform(-0.15, 0.15, 50)
    y = rng.uniform(-0.08, 0.08, 50)
    ours = np.array(align.distort(x, y, TRUE[FL]["distortion"])).T
    theirs = cv2.projectPoints(np.column_stack([x, y, np.ones(50)]), np.zeros(3), np.zeros(3), np.eye(3), TRUE[FL]["distortion"])[0].reshape(-1, 2)
    check("align.distort() is OpenCV's lens model", np.abs(ours - theirs).max() < 1e-12)
    spot = np.array([[20., -10, 450]])  # On the plane at 450 mm
    straight = {name: {**TRUE[name], "distortion": np.zeros(5)} for name in (FL, COLOUR)}
    seen = TRUE[FL]["matrix"] @ spot[0] / 450
    through = align.homography(TRUE, 450) @ seen
    drawn = TRUE[COLOUR]["matrix"] @ (TRUE["R"] @ spot[0] + TRUE["t"])
    check("align.homography() takes an FL pixel to the colour pixel of the same spot", np.abs(through / through[2] - drawn / drawn[2]).max() < 1e-6)

    texture, centres, middle = dots_texture()
    millimetres = TRUE[COLOUR]["matrix"][0, 0] / 6  # Colour preview pixels per mm at 1 mm distance: x mm / distance
    for label, calibration in (("true cameras", TRUE), ("calibrate.py's result", found)):
        print(f"  With the {label}:")
        for distance in (300, 450, 600):
            shown, pixels, offset = previews(texture, middle, distance)
            off = laid_over(shown, pixels, calibration, {**start, "distance": distance})
            worst = np.sqrt((off ** 2).sum(axis=1)).max()
            limit = 0.3 if calibration is TRUE else 1.0
            check(f"plane and slider at {distance} mm: {len(off)} dots in both pictures, worst {worst:.2f} preview pixels = {worst * distance / millimetres:.2f} mm (limit {limit})",
                  len(off) >= 12 and worst < limit)  # At 300 mm the colour camera, 32 mm to the side, no longer sees the last column
            if distance == 450 and calibration is found:
                cv2.imwrite(str(folder / "overlay_450_slider_450.png"), align.overlay(shown[COLOUR], shown[FL], {**start, "distance": 450}, found, pixels))
        shown, pixels, offset = previews(texture, middle, 450)
        spots = np.column_stack([centres - middle + [4, -2], np.full(15, 450.)])
        for wrong in (380, 550):
            off = laid_over(shown, pixels, calibration, {**start, "distance": wrong})
            expected = ((project(COLOUR, spots * wrong / 450) - project(COLOUR, spots)) / 6).mean(axis=0)  # The FL camera cannot tell a spot from one on the same ray at the slider's distance
            measured = off.mean(axis=0)
            check(f"plane at 450 mm, slider at {wrong}: shifted by ({measured[0]:.1f}, {measured[1]:.1f}) preview pixels, "
                  f"geometry says ({expected[0]:.1f}, {expected[1]:.1f}) = {np.linalg.norm(expected) * 450 / millimetres:.1f} mm",
                  len(off) == 15 and np.abs(measured - expected).max() < 1)
            if calibration is found:
                cv2.imwrite(str(folder / f"overlay_450_slider_{wrong}.png"), align.overlay(shown[COLOUR], shown[FL], {**start, "distance": wrong}, found, pixels))
    off = laid_over(shown, pixels, TRUE, {**start, "x": 3})
    width = shown[COLOUR].shape[1]
    check(f"fine-tune: X offset 3 % moves the FL picture {off[:, 0].mean():.1f} preview pixels right (3 % of {width} is {0.03 * width:.1f})",
          np.abs(off - [0.03 * width, 0]).max() < 0.5)
    board = board_texture()[0]
    for distance in (300, 450, 600):  # Automatic distance: on the board, which has more to match than the dots
        seen, pixels, offset = previews(board, np.array(board.shape[::-1]) * TEXEL / 2, distance)
        automatic = align.find_distance(seen[COLOUR], seen[FL], TRUE, pixels)
        check(f"board at {distance} mm: automatic distance says {automatic and round(automatic, 1)}", automatic is not None and abs(automatic - distance) < 0.01 * distance)
    down, across = np.mgrid[0:1080, 0:1920]
    for size in (60, 150, 300):  # Pixels
        glow = np.exp(-((across - 900) / size) ** 2 - ((down - 500) / size) ** 2) * 100 + 20 + rng.normal(0, 5, (1080, 1920))
        glow = tevs.preview(np.clip(glow, 0, 1023).astype(np.uint16) << 6, 1)
        check(f"only a glow {size} pixels wide on black: automatic distance finds nothing", align.find_distance(seen[COLOUR], glow, TRUE, pixels) is None)
    for twist in ((0, 0), (1.5, 6), (-3, -11)):  # The FL camera turned since the calibration: TRUE is how it is now
        before = {**TRUE, "R": TRUE["R"] @ np.linalg.inv(np.linalg.inv(TRUE["R"]) @ align.twisted(TRUE, twist)["R"])}
        found_twist = align.find_twist(seen[COLOUR], seen[FL], before, pixels)
        said = found_twist and tuple(round(float(x), 1) for x in found_twist[0])
        check(f"FL camera turned by {twist} degrees: find_twist() says {said}", said is not None and max(abs(a - b) for a, b in zip(said, twist)) < 0.5)
    check("only a glow: find_twist() finds nothing", align.find_twist(seen[COLOUR], glow, TRUE, pixels) is None)
    dim, average = np.full((108, 192), 3 << 6, np.uint16), None
    dim[:, 96:] = 5 << 6
    for _ in range(80):
        average = shared.averaged(average, np.maximum(dim + (rng.normal(0, 3, dim.shape) * 64).astype(int), 0).astype(np.uint16))
    check(f"averaged(): noise of 3 on a dim scene becomes {average[:, 96:].std() / 64:.2f}", average[:, 96:].std() / 64 < 0.7)
    bright = np.full((108, 192), 200 << 6, np.uint16)
    check("averaged(): a bright frame stands for itself at once", shared.averaged(average, bright) is bright)
    size = (seen[COLOUR].shape[1], seen[COLOUR].shape[0])
    across, down = np.meshgrid((np.arange(518) + 0.5) * size[0] / 518 - 0.5, (np.arange(392) + 0.5) * size[1] / 392 - 0.5)
    looks = cv2.undistortPoints(np.stack([across, down], axis=-1).reshape(-1, 1, 2), align.preview_matrix(TRUE[COLOUR]["matrix"], pixels[COLOUR]), TRUE[COLOUR]["distortion"]).reshape(-1, 2)
    normal = TRUE["R"][:, 2]  # Of the plane facing the FL camera, as the colour camera sees it
    plane_depth = (1 / (np.column_stack([looks, np.ones(len(looks))]) @ normal)).reshape(392, 518).astype(np.float32)  # Any scale will do
    for moved in ({}, {"x": 5, "roll": 10, "scale": 1.2}):
        values = {**start, "distance": 420, **moved}
        flat = align.placing(TRUE, pixels, size, (1920, 1080), values)
        shaped = align.draping(TRUE, pixels, size, values, plane_depth)
        there = cv2.erode((shaped[0] > -0.5).astype(np.uint8), np.ones((9, 9), np.uint8), borderValue=0) > 0  # Moved, the picture's edge comes into view: no depth beyond it
        apart = max(np.abs(a - b)[there].max() for a, b in zip(flat, shaped))
        check(f"a flat depth map lays the FL picture where the plane does{', with the other sliders moved' if moved else ''}: {apart:.2f} FL pixels apart at most, over {there.mean():.0%} of the picture",
              apart < (3 if moved else 0.5) and there.mean() > 0.6)  # Moved: the sliders act before the lens distortion in one, after it in the other. 2.2 pixels here, 0.16 mm
    automatic = align.find_distance(seen[COLOUR], seen[FL], TRUE, pixels, plane_depth)
    check(f"board at 600 mm, with a flat depth map: automatic distance says {automatic and round(automatic, 1)}", automatic is not None and abs(automatic - 600) < 6)
    check("only a glow, with a depth map: automatic distance finds nothing", align.find_distance(seen[COLOUR], glow, TRUE, pixels, plane_depth) is None)
    wrong_size = align.unusable(TRUE, {FL: (1280, 720), COLOUR: (4032, 3040)})
    check(f"another FL size is refused: {wrong_size}", wrong_size is not None and align.unusable(TRUE, {FL: (1920, 1080), COLOUR: (4032, 3040)}) is None)
    placed = dot_centres(align.overlay(np.zeros_like(shown[COLOUR]), shown[FL], start)[:, :, 0])
    colour = dot_centres(shown[COLOUR].max(axis=2))
    stretch = (np.ptp(placed[:, 1]) / np.ptp(colour[:, 1])) / (np.ptp(placed[:, 0]) / np.ptp(colour[:, 0]))
    print(f"  Without a calibration the FL picture is fitted to the colour picture's shape: its dots are {stretch:.2f} times "
          "farther apart down than across, which no slider undoes")

    if args.keep:
        print(f"\nPictures and overlay_*.png are in {folder}")
    else:
        shutil.rmtree(folder)
    if failed:
        sys.exit(f"\n{len(failed)} CHECKS FAILED:\n  " + "\n  ".join(failed))
    print("\nAll checks passed. Not checked here: the real cameras, lenses and mount")
