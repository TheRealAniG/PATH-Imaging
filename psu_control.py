"""The Keysight EDU36311A power supply over USB: send it SCPI commands, read its answers.

On the Pi the supply appears as /dev/usbtmc0 (Linux's usbtmc driver). Each command is one line of text; a command
ending in ? is a query and the supply answers with one line. Channels: 1 = 6 V / 5 A, 2 and 3 = 30 V / 1 A.

    with PSU() as psu:
        print(psu.query("*IDN?"))
        psu.write("VOLT 5, (@1)")
        print(psu.query("MEAS:VOLT? (@1)"))

Needs, once, a udev rule so the device is not root's only:
    echo 'SUBSYSTEM=="usbmisc", KERNEL=="usbtmc*", ATTRS{idVendor}=="2a8d", GROUP="path", MODE="0660"' \
        | sudo tee /etc/udev/rules.d/99-keysight-usbtmc.rules
    sudo udevadm control --reload && sudo udevadm trigger

    python psu_control.py       what the supply says it is, and the three outputs' settings
"""
import os

DEVICE = "/dev/usbtmc0"
READ_SIZE = 4096  # Bytes: any answer of this supply fits


def psu_open(device=DEVICE):
    return open(device, "r+b", buffering=0)  

def psu_write(psu, command):
    psu.write((command + "\n").encode("ascii"))

def psu_read(psu):
    return psu.read(4096).decode("ascii").strip()

def psu_query(psu, command):
    psu_write(psu, command)
    return psu_read(psu)


if __name__ == "__main__":  # Resets the supply, then checks it is in its power-on state: all outputs off
    psu = psu_open()

    psu_write(psu, "*RST")  # Power-on settings: outputs off, 0 V, current limits 5, 1, 1 A
    print("reset done:", psu_query(psu, "*OPC?"))  # Answers 1 once the reset is done


    identity = psu_query(psu, "*IDN?")  # Maker, model, serial number, firmware versions
    model = identity.split(",")[1] 
    print("the model is", identity.split(",")[0:1]) # The second of the four fields
    assert model == "EDU36311A", f"not an EDU36311A: {identity}"

    limit1 = float(psu_query(psu, "CURR? (@1)"))  # Current limit, amps
    volts1 = float(psu_query(psu, "VOLT? (@1)"))  # Set voltage, volts
    amps1 = float(psu_query(psu, "MEAS:CURR? (@1)"))  # Measured current, amps
    print(f"CH1: limit {limit1} A, set {volts1} V, measured {amps1:.6f} A")
    assert abs(limit1 - 5) < 0.001, f"CH1 current limit {limit1} A, not 5 A"
    assert abs(volts1) < 0.001, f"CH1 set to {volts1} V, not 0"
    assert abs(amps1) < 0.001, f"CH1 measures {amps1} A with its output off"  # Noise is around 0.0001 A

    limit2 = float(psu_query(psu, "CURR? (@2)"))  # Current limit, amps
    volts2 = float(psu_query(psu, "VOLT? (@2)"))  # Set voltage, volts
    amps2 = float(psu_query(psu, "MEAS:CURR? (@2)"))  # Measured current, amps
    print(f"CH2: limit {limit2} A, set {volts2} V, measured {amps2:.6f} A")
    assert abs(limit2 - 1) < 0.001, f"CH2 current limit {limit2} A, not 1 A"
    assert abs(volts2) < 0.001, f"CH2 set to {volts2} V, not 0"
    assert abs(amps2) < 0.001, f"CH2 measures {amps2} A with its output off"  # Noise is around 0.0001 A

    limit3 = float(psu_query(psu, "CURR? (@3)"))  # Current limit, amps
    volts3 = float(psu_query(psu, "VOLT? (@3)"))  # Set voltage, volts
    amps3 = float(psu_query(psu, "MEAS:CURR? (@3)"))  # Measured current, amps
    print(f"CH3: limit {limit3} A, set {volts3} V, measured {amps3:.6f} A")
    assert abs(limit3 - 1) < 0.001, f"CH3 current limit {limit3} A, not 1 A"
    assert abs(volts3) < 0.001, f"CH3 set to {volts3} V, not 0"
    assert abs(amps3) < 0.001, f"CH3 measures {amps3} A with its output off"  # Noise is around 0.0001 A

    print("Reset OK")

