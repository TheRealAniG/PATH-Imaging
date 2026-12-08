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
    return psu.read()

def psu_query(psu, command):
    psu_write(psu, command)
    return psu_read(pus)


if __name__ == "__main__":  # Only asks: changes nothing on the supply
    with PSU() as psu:
        print(psu.query("*IDN?"))
        for channel in (1, 2, 3):
            output = psu.query(f"OUTP? (@{channel})")
            settings = psu.query(f"APPL? CH{channel}")  # "volts,amps" it is set to
            print(f"CH{channel}  output {'on' if output == '1' else 'off'}  set to {settings}")
        print("errors:", psu.query("SYST:ERR?"))
