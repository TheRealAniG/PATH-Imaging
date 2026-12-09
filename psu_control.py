
DEVICE = "/dev/usbtmc0"
READ_SIZE = 4096  # Bytes: any answer of this supply fits
PICTURE_SECONDS = 10  # How long psu_picture_setting() keeps channels 2 and 3 on
VOLT_TOLERANCE = 0.1  # Volts the measurement may be above the setting before it counts as exceeding
CURR_TOLERANCE = 0.01  # Amps, the same for the current
VOLT_RANGE = (0, 30.9)  # Volts psu_picture_setting() accepts for channels 2 and 3: the supply's range
CURR_RANGE = (0.001, 1)  # Amps it accepts as their current limit: the supply's least, and our cap


import time

psu = open(DEVICE, "r+b", buffering=0)  # The one supply, opened when this file is run or imported


def psu_write(command):
    psu.write((command + "\n").encode("ascii"))

def psu_read():  # One answer: a number if it is one ("+5.00000000E+00" -> 5.0), otherwise the text without its line end
    answer = psu.read(READ_SIZE).decode("ascii").strip()
    try:
        return float(answer)
    except ValueError:  # Names, errors, lists like "1,1" or "5.0,1.0"
        return answer

def psu_query(command):
    psu_write(command)
    return psu_read()


def psu_reset():  # Power-on settings: all outputs off, 0 V, current limits 5, 1, 1 A; and an empty error list
    psu_write("*RST")
    psu_write("*CLS")  # *RST leaves old errors in the list
    print("reset: done" if psu_query("*OPC?") == 1 else "reset: the supply did not confirm")  # Answers 1 once both are done


def psu_picture_setting(V2, A2, V3, A3, during=None, during_after=1):
    """Channels 2 and 3 on for PICTURE_SECONDS: V2, V3 in volts, current limits A2, A3 in amps (VOLT_RANGE,
    CURR_RANGE at the top); anything outside is refused before the supply is touched. Measures both channels the whole
    time and prints each reading; if either goes above its setting or switches itself off, stops at once. Always ends
    with psu_reset(), so every output is off afterwards. during: a function called once, during_after seconds after
    the outputs went on (camera_ui.py saves the picture there). Returns None if the full time ran without a problem,
    otherwise the problem as text."""
    for channel, volts, amps in ((2, V2, A2), (3, V3, A3)):
        if not VOLT_RANGE[0] <= volts <= VOLT_RANGE[1]:
            raise ValueError(f"CH{channel}: {volts} V is outside {VOLT_RANGE[0]} to {VOLT_RANGE[1]} V")
        if not CURR_RANGE[0] <= amps <= CURR_RANGE[1]:
            raise ValueError(f"CH{channel}: {amps} A is outside {CURR_RANGE[0]} to {CURR_RANGE[1]} A")
    try:
        psu_write("*CLS")  # So the check below sees only errors from these settings
        psu_write(f"VOLT {V2}, (@2)")
        psu_write(f"CURR {A2}, (@2)")
        psu_write(f"VOLT {V3}, (@3)")
        psu_write(f"CURR {A3}, (@3)")
        error = psu_query("SYST:ERR?")
        if not error.startswith("+0"):
            print(f"the supply refused a setting: {error}")
            return f"the supply refused a setting: {error}"
        psu_write("OUTP ON, (@2,3)")
        started = time.monotonic()
        problem = None
        while time.monotonic() < started + PICTURE_SECONDS:
            if during is not None and time.monotonic() >= started + during_after:
                during()
                during = None  # Only once
            volts2 = psu_query("MEAS:VOLT? (@2)")
            volts3 = psu_query("MEAS:VOLT? (@3)")
            amps2 = psu_query("MEAS:CURR? (@2)")
            amps3 = psu_query("MEAS:CURR? (@3)")
            print(f"{time.monotonic() - started:4.2f} s  CH2 {volts2:.3f} V {amps2:.4f} A  CH3 {volts3:.3f} V {amps3:.4f} A")
            on = psu_query("OUTP? (@2,3)")  # "1,1" while both are on; protection switches one off
            if volts2 > V2 + VOLT_TOLERANCE or amps2 > A2 + CURR_TOLERANCE:
                problem = f"CH2 exceeded: {volts2} V, {amps2} A (set {V2} V, {A2} A)"
            if volts3 > V3 + VOLT_TOLERANCE or amps3 > A3 + CURR_TOLERANCE:
                problem = f"CH3 exceeded: {volts3} V, {amps3} A (set {V3} V, {A3} A)"
            if on != "1,1":
                problem = f"an output switched itself off: {on}"
            if problem:
                print(problem)
                break
            time.sleep(1)  # Let the supply update its own display between checks
        if during is not None:  # Stopped before during_after: still take the picture, it will be marked
            during()
        return problem
    finally:  # Also after an error or Ctrl+C
        psu_reset()


def psu_init():
    """Reset the supply, then check it is an EDU36311A in its power-on state: all outputs off, 0 V, current limits
    5, 1, 1 A, no current flowing. Stops with an AssertionError naming what is wrong."""
    psu_reset()

    identity = psu_query("*IDN?")  # Maker, model, serial number, firmware versions
    model = identity.split(",")[0:2] 
    print("the model is", model) # The second of the four fields
    assert model[1] == "EDU36311A", f"not an EDU36311A: {identity}"

    reset_state = {  # Each channel after a reset: current limit in amps (its maximum), set voltage in volts
        1: {"limit": 5, "volts": 0},  # CH1, the 6 V output
        2: {"limit": 1, "volts": 0},  # CH2, a 30 V output
        3: {"limit": 1, "volts": 0},  # CH3, the other 30 V output
    }
    for channel, expected in reset_state.items():
        limit = psu_query(f"CURR? (@{channel})")  # Current limit, amps
        volts = psu_query(f"VOLT? (@{channel})")  # Set voltage, volts
        amps = psu_query(f"MEAS:CURR? (@{channel})")  # Measured current, amps
        print(f"CH{channel}: limit {limit} A, set {volts} V, measured {amps:.6f} A")
        assert abs(limit - expected["limit"]) < 0.001, f"CH{channel} current limit {limit} A, not {expected['limit']} A"
        assert abs(volts - expected["volts"]) < 0.001, f"CH{channel} set to {volts} V, not {expected['volts']} V"
        assert abs(amps) < 0.001, f"CH{channel} measures {amps} A with its output off"  # Noise is around 0.0001 A

    print("PSU initilized OK!")


if __name__ == "__main__":
    psu_init()
    psu_picture_setting(5, 1, 5, 1)