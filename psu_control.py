
DEVICE = "/dev/usbtmc0"
READ_SIZE = 4096  # Bytes: any answer of this supply fits


_psu = None  # The one supply, opened by the first psu_write()


def psu_write(command):
    global _psu
    if _psu is None:
        _psu = open(DEVICE, "r+b", buffering=0)
    _psu.write((command + "\n").encode("ascii"))

def psu_read():  # One answer: a number if it is one ("+5.00000000E+00" -> 5.0), otherwise the text without its line end
    answer = _psu.read(READ_SIZE).decode("ascii").strip()
    try:
        return float(answer)
    except ValueError:  # Names, errors, lists like "1,1" or "5.0,1.0"
        return answer

def psu_query(command):
    psu_write(command)
    return psu_read()

import time

PICTURE_SECONDS = 3  # How long psu_picture_setting() keeps channels 2 and 3 on
VOLT_TOLERANCE = 0.1  # Volts the measurement may be above the setting before it counts as exceeding
CURR_TOLERANCE = 0.01  # Amps, the same for the current


def psu_reset():  # Power-on settings: all outputs off, 0 V, current limits 5, 1, 1 A; and an empty error list
    psu_write("*RST")
    psu_write("*CLS")  # *RST leaves old errors in the list
    print("reset: done" if psu_query("*OPC?") == 1 else "reset: the supply did not confirm")  # Answers 1 once both are done


def psu_picture_setting(V2, A2, V3, A3):
    """Channels 2 and 3 on for PICTURE_SECONDS: V2, V3 in volts, current limits A2, A3 in amps (above 1 A lowered to
    1 A). Measures both channels the whole time; if either goes above its setting or switches itself off, stops at
    once. Always ends with psu_reset(), so every output is off afterwards. Returns True if the full time ran."""
    A2 = min(A2, 1)
    A3 = min(A3, 1)
    for channel, volts in ((2, V2), (3, V3)):
        if not 0 <= volts <= 30.9:
            raise ValueError(f"CH{channel}: {volts} V is outside 0 to 30.9 V")
    try:
        psu_write("*CLS")  # So the check below sees only errors from these settings
        psu_write(f"VOLT {V2}, (@2)")
        psu_write(f"CURR {A2}, (@2)")
        psu_write(f"VOLT {V3}, (@3)")
        psu_write(f"CURR {A3}, (@3)")
        error = psu_query("SYST:ERR?")
        if not error.startswith("+0"):
            print(f"the supply refused a setting: {error}")
            return False
        psu_write("OUTP ON, (@2,3)")
        end = time.monotonic() + PICTURE_SECONDS
        while time.monotonic() < end:
            volts2, volts3 = (float(v) for v in psu_query("MEAS:VOLT? (@2,3)").split(","))
            amps2, amps3 = (float(a) for a in psu_query("MEAS:CURR? (@2,3)").split(","))
            on = psu_query("OUTP? (@2,3)")  # "1,1" while both are on; protection switches one off
            if volts2 > V2 + VOLT_TOLERANCE or amps2 > A2 + CURR_TOLERANCE:
                print(f"CH2 exceeded: {volts2} V, {amps2} A (set {V2} V, {A2} A)")
                return False
            if volts3 > V3 + VOLT_TOLERANCE or amps3 > A3 + CURR_TOLERANCE:
                print(f"CH3 exceeded: {volts3} V, {amps3} A (set {V3} V, {A3} A)")
                return False
            if on != "1,1":
                print(f"an output switched itself off: {on}")
                return False
        return True
    finally:  # Also after an error or Ctrl+C
        psu_reset()


if __name__ == "__main__":  # Resets the supply, then checks it is in its power-on state: all outputs off
    psu_reset()

    identity = psu_query("*IDN?")  # Maker, model, serial number, firmware versions
    model = identity.split(",")[1] 
    print("the model is", identity.split(",")[0:2]) # The second of the four fields
    assert model == "EDU36311A", f"not an EDU36311A: {identity}"

    limit1 = psu_query("CURR? (@1)")  # Current limit, amps
    volts1 = psu_query("VOLT? (@1)")  # Set voltage, volts
    amps1 = psu_query("MEAS:CURR? (@1)")  # Measured current, amps
    print(f"CH1: limit {limit1} A, set {volts1} V, measured {amps1:.6f} A")
    assert abs(limit1 - 5) < 0.001, f"CH1 current limit {limit1} A, not 5 A"
    assert abs(volts1) < 0.001, f"CH1 set to {volts1} V, not 0"
    assert abs(amps1) < 0.001, f"CH1 measures {amps1} A with its output off"  # Noise is around 0.0001 A

    limit2 = psu_query("CURR? (@2)")  # Current limit, amps
    volts2 = psu_query("VOLT? (@2)")  # Set voltage, volts
    amps2 = psu_query("MEAS:CURR? (@2)")  # Measured current, amps
    print(f"CH2: limit {limit2} A, set {volts2} V, measured {amps2:.6f} A")
    assert abs(limit2 - 1) < 0.001, f"CH2 current limit {limit2} A, not 1 A"
    assert abs(volts2) < 0.001, f"CH2 set to {volts2} V, not 0"
    assert abs(amps2) < 0.001, f"CH2 measures {amps2} A with its output off"  # Noise is around 0.0001 A

    limit3 = psu_query("CURR? (@3)")  # Current limit, amps
    volts3 = psu_query("VOLT? (@3)")  # Set voltage, volts
    amps3 = psu_query("MEAS:CURR? (@3)")  # Measured current, amps
    print(f"CH3: limit {limit3} A, set {volts3} V, measured {amps3:.6f} A")
    assert abs(limit3 - 1) < 0.001, f"CH3 current limit {limit3} A, not 1 A"
    assert abs(volts3) < 0.001, f"CH3 set to {volts3} V, not 0"
    assert abs(amps3) < 0.001, f"CH3 measures {amps3} A with its output off"  # Noise is around 0.0001 A

    print("Reset OK")

