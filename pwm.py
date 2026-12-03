"""The two LED drivers' PWM lines, on a Raspberry Pi 5 / CM5. camera_ui.py's LED row calls set() and close().

    LED 1   GPIO 12   header pin 32   PWM0 channel 0
    LED 2   GPIO 13   header pin 33   PWM0 channel 1

The Pi's RP1 chip makes the signal in hardware, so it keeps its timing while the cameras and a recording load the
CPU. Each channel has its own frequency and duty cycle. Linux offers the chip as files under /sys/class/pwm, which
this file writes. Needs, once:

    /boot/firmware/config.txt   dtoverlay=pwm-2chan,pin=12,func=4,pin2=13,func2=4   then reboot
    sudo usermod -aG gpio $USER                                                      then log out and back in

    python pwm.py 250 50        both LEDs at 250 Hz, 50 % on, until Ctrl+C
"""
import os
from pathlib import Path
import sys
import time

SYSFS = Path("/sys/class/pwm")
RP1_PWM0 = "1f00098000.pwm"  # The RP1's PWM0 by its address: its number differs between kernels (pwmchip0, pwmchip2)
OVERLAY = "dtoverlay=pwm-2chan,pin=12,func=4,pin2=13,func2=4"
CHANNELS = {"LED 1": 0, "LED 2": 1}  # By name: the PWM0 channel. The order the UI shows them
FREQUENCY_HZ = 250  # At start
DUTY_PERCENT = 50  # At start, once switched on
FREQUENCY_RANGE = (100, 1000)  # Lowest, highest, Hz. The duty cycle: 0 to 100 %
PERMISSION_WAIT = 2  # Seconds: a new channel's files are root's until udev hands them to the gpio group

_opened = {}  # By channel name: its folder /sys/class/pwm/pwmchipN/pwmM, once set() has used it


def find_chip():  # The PWM0 folder, or None
    for chip in sorted(SYSFS.glob("pwmchip*")):
        if RP1_PWM0 in str(chip.resolve()):  # The folder is a link into the device's own path, which has the address
            return chip
    return None


def unavailable():  # Why the LEDs cannot be driven on this machine, or None if they can
    if find_chip() is None:
        return f"No PWM: add {OVERLAY} to /boot/firmware/config.txt and reboot"
    return None


def _write(folder, name, value):
    (folder / name).write_text(str(value))


def _read(folder, name):
    return int((folder / name).read_text())


def _open(name):
    """The channel's folder, asked from the kernel on first use. A run that was killed leaves its channel there (and
    its LED on): then it is taken over as it is."""
    if name in _opened:
        return _opened[name]
    chip = find_chip()
    if chip is None:
        raise OSError(unavailable())
    channel = CHANNELS[name]
    folder = chip / f"pwm{channel}"
    if not folder.exists():
        _write(chip, "export", channel)
    deadline = time.monotonic() + PERMISSION_WAIT
    while not os.access(folder / "duty_cycle", os.W_OK):
        if time.monotonic() > deadline:
            raise PermissionError(f"May not write {folder}: sudo usermod -aG gpio $USER, then log out and back in")
        time.sleep(0.05)
    _opened[name] = folder
    return folder


def set(name, frequency, duty, on):
    """Drive one LED: frequency in Hz, duty in percent of the time on. Off holds the line low.
    Raises ValueError outside FREQUENCY_RANGE or 0 to 100 %, OSError with the reason if the kernel refuses."""
    low, high = FREQUENCY_RANGE
    if not low <= frequency <= high:
        raise ValueError(f"frequency {frequency:g} Hz is outside {low} to {high} Hz")
    if not 0 <= duty <= 100:
        raise ValueError(f"duty cycle {duty:g} % is outside 0 to 100 %")
    folder = _open(name)
    period = round(1e9 / frequency)  # The kernel counts in nanoseconds
    if on:
        high = round(period * duty / 100)
    else:
        high = 0
    # The kernel refuses a high time longer than the period, at every single write. So when the period shrinks below
    # the old high time the high time goes first, otherwise the period: no step in between where the LED goes dark.
    if period < _read(folder, "duty_cycle"):
        _write(folder, "duty_cycle", high)
        _write(folder, "period", period)
    else:
        _write(folder, "period", period)
        _write(folder, "duty_cycle", high)
    _write(folder, "enable", int(on))


def close():  # Both LEDs off. Also for a channel set() never reached
    for folder in _opened.values():
        try:
            _write(folder, "duty_cycle", 0)
            _write(folder, "enable", 0)
        except OSError:
            pass
    _opened.clear()


if __name__ == "__main__":
    if len(sys.argv) != 3:
        sys.exit("python pwm.py FREQUENCY_HZ DUTY_PERCENT")
    try:
        for led in CHANNELS:
            set(led, float(sys.argv[1]), float(sys.argv[2]), True)
        print(f"Both LEDs at {sys.argv[1]} Hz, {sys.argv[2]} % on. Ctrl+C switches them off.")
        while True:
            time.sleep(1)
    except KeyboardInterrupt:
        pass
    except ValueError as error:
        sys.exit(str(error))
    finally:
        close()
