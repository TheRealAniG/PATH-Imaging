
DEVICE = "/dev/usbtmc0"
READ_SIZE = 4096  # Bytes: any answer of this supply fits


_psu = None  # The one supply, opened by the first psu_write()


def psu_write(command):
    global _psu
    if _psu is None:
        _psu = open(DEVICE, "r+b", buffering=0)
    _psu.write((command + "\n").encode("ascii"))

def psu_read():
    return _psu.read(READ_SIZE).decode("ascii").strip()

def psu_query(command):
    psu_write(command)
    return psu_read()


if __name__ == "__main__":  # Resets the supply, then checks it is in its power-on state: all outputs off
    psu_write("*RST")  # Power-on settings: outputs off, 0 V, current limits 5, 1, 1 A
    print("reset done:", psu_query("*OPC?"))  # Answers 1 once the reset is done


    identity = psu_query("*IDN?")  # Maker, model, serial number, firmware versions
    model = identity.split(",")[1] 
    print("the model is", identity.split(",")[0:2]) # The second of the four fields
    assert model == "EDU36311A", f"not an EDU36311A: {identity}"

    limit1 = float(psu_query("CURR? (@1)"))  # Current limit, amps
    volts1 = float(psu_query("VOLT? (@1)"))  # Set voltage, volts
    amps1 = float(psu_query("MEAS:CURR? (@1)"))  # Measured current, amps
    print(f"CH1: limit {limit1} A, set {volts1} V, measured {amps1:.6f} A")
    assert abs(limit1 - 5) < 0.001, f"CH1 current limit {limit1} A, not 5 A"
    assert abs(volts1) < 0.001, f"CH1 set to {volts1} V, not 0"
    assert abs(amps1) < 0.001, f"CH1 measures {amps1} A with its output off"  # Noise is around 0.0001 A

    limit2 = float(psu_query("CURR? (@2)"))  # Current limit, amps
    volts2 = float(psu_query("VOLT? (@2)"))  # Set voltage, volts
    amps2 = float(psu_query("MEAS:CURR? (@2)"))  # Measured current, amps
    print(f"CH2: limit {limit2} A, set {volts2} V, measured {amps2:.6f} A")
    assert abs(limit2 - 1) < 0.001, f"CH2 current limit {limit2} A, not 1 A"
    assert abs(volts2) < 0.001, f"CH2 set to {volts2} V, not 0"
    assert abs(amps2) < 0.001, f"CH2 measures {amps2} A with its output off"  # Noise is around 0.0001 A

    limit3 = float(psu_query("CURR? (@3)"))  # Current limit, amps
    volts3 = float(psu_query("VOLT? (@3)"))  # Set voltage, volts
    amps3 = float(psu_query("MEAS:CURR? (@3)"))  # Measured current, amps
    print(f"CH3: limit {limit3} A, set {volts3} V, measured {amps3:.6f} A")
    assert abs(limit3 - 1) < 0.001, f"CH3 current limit {limit3} A, not 1 A"
    assert abs(volts3) < 0.001, f"CH3 set to {volts3} V, not 0"
    assert abs(amps3) < 0.001, f"CH3 measures {amps3} A with its output off"  # Noise is around 0.0001 A

    print("Reset OK")

