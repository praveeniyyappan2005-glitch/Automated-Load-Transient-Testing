# pdn_transient_test.py
# Instruments: Keithley 2380 (load), Keysight DSOX6004A (scope),
#              Keithley DMM6500 (DMM), Keithley 2230-30-1 (supply)

import pyvisa
import csv
import time
import datetime
import numpy as np

RAILS = {
    "3V6": {"nominal": 3.6, "max_current": 2.5, "tolerance": 0.05},
    "1V8": {"nominal": 1.8, "max_current": 3.0, "tolerance": 0.05},
    "3V3": {"nominal": 3.3, "max_current": 3.0, "tolerance": 0.05},
    "2V5": {"nominal": 2.5, "max_current": 1.5, "tolerance": 0.05},
}

TRANSIENT_PARAMS = {
    "low_load_pct": 0.10,   # 10% of max current
    "high_load_pct": 1.00,  # 100% of max current
    "dwell_time_s": 0.5,    # time at each load level
    "captures": 10,         # number of captures per rail
    "undershoot_limit_pct": 0.05,
    "settling_time_limit_us": 500,
}

def init_instruments(rm):
    supply = rm.open_resource("TCPIP::192.168.1.10::INSTR")
    load   = rm.open_resource("TCPIP::192.168.1.11::INSTR")
    scope  = rm.open_resource("TCPIP::192.168.1.12::INSTR")
    dmm    = rm.open_resource("TCPIP::192.168.1.13::INSTR")
    # Reset all
    for inst in [supply, load, scope, dmm]:
        inst.write("*RST")
        inst.write("*CLS")
    return supply, load, scope, dmm

def configure_scope_for_transient(scope, rail_nominal_v):
    scope.write("CHAN1:DISP ON")
    scope.write(f"CHAN1:SCAL {rail_nominal_v * 0.05:.3f}")  # 5% of nominal per div
    scope.write("CHAN1:COUP DC")
    scope.write("TIM:SCAL 200E-6")      # 200µs/div → 2ms total window
    scope.write("TRIG:EDGE:SOUR CHAN2") # Trigger on load current channel
    scope.write("TRIG:EDGE:LEV 0.5")
    scope.write("TRIG:EDGE:SLOP POS")
    scope.write("ACQ:TYPE NORM")

def run_transient_capture(load, scope, rail, params, capture_idx):
    nom = params["nominal"]
    ilow  = params["max_current"] * TRANSIENT_PARAMS["low_load_pct"]
    ihigh = params["max_current"] * TRANSIENT_PARAMS["high_load_pct"]

    # Set load to low
    load.write(f"CURR {ilow:.3f}")
    load.write("INP ON")
    time.sleep(TRANSIENT_PARAMS["dwell_time_s"])

    # Arm scope
    scope.write("SING")
    time.sleep(0.1)

    # Step load to high
    load.write(f"CURR {ihigh:.3f}")
    time.sleep(TRANSIENT_PARAMS["dwell_time_s"])

    # Step load back to low
    load.write(f"CURR {ilow:.3f}")
    time.sleep(TRANSIENT_PARAMS["dwell_time_s"])

    # Read waveform data from scope
    scope.write("WAV:SOUR CHAN1")
    scope.write("WAV:FORM ASCII")
    scope.write("WAV:POIN 1000")
    raw = scope.query("WAV:DATA?")
    waveform = np.array([float(x) for x in raw.split(",")])

    # Calculate undershoot, overshoot, settling time
    undershoot = nom - np.min(waveform)
    overshoot  = np.max(waveform) - nom
    # Settling time: first point where voltage stays within 2% of nominal
    settled_idx = next(
        (i for i in range(len(waveform)) if abs(waveform[i] - nom) < 0.02 * nom),
        len(waveform)
    )
    settling_us = settled_idx * 2  # assuming 2µs per sample at 500kSa/s

    # Save waveform
    ts = datetime.datetime.now().strftime("%Y%m%d_%H%M%S")
    fname = f"waveforms/{rail}_cap{capture_idx}_{ts}.csv"
    np.savetxt(fname, waveform, delimiter=",")

    result = {
        "rail": rail,
        "capture": capture_idx,
        "undershoot_mV": undershoot * 1000,
        "overshoot_mV": overshoot * 1000,
        "settling_us": settling_us,
        "pass": (
            undershoot < nom * TRANSIENT_PARAMS["undershoot_limit_pct"] and
            settling_us < TRANSIENT_PARAMS["settling_time_limit_us"]
        ),
        "timestamp": ts,
        "waveform_file": fname,
    }
    return result

def generate_report(results):
    with open("test_report.csv", "w", newline="") as f:
        writer = csv.DictWriter(f, fieldnames=results[0].keys())
        writer.writeheader()
        writer.writerows(results)

    # Statistics per rail
    print("\n===== TEST SUMMARY =====")
    for rail in RAILS:
        rail_res = [r for r in results if r["rail"] == rail]
        passes = sum(1 for r in rail_res if r["pass"])
        avg_us  = np.mean([r["undershoot_mV"] for r in rail_res])
        print(f"{rail}: {passes}/{len(rail_res)} PASS | "
              f"Avg undershoot: {avg_us:.1f}mV")

def main():
    rm = pyvisa.ResourceManager()
    supply, load, scope, dmm = init_instruments(rm)

    # Power up
    supply.write("INST CH1")
    supply.write("VOLT 5.0")
    supply.write("CURR 3.0")
    supply.write("OUTP ON")
    time.sleep(2)  # wait for sequencing

    all_results = []

    for rail, params in RAILS.items():
        configure_scope_for_transient(scope, params["nominal"])
        for cap in range(TRANSIENT_PARAMS["captures"]):
            result = run_transient_capture(load, scope, rail, params, cap)
            all_results.append(result)
            status = "PASS" if result["pass"] else "FAIL"
            print(f"  {rail} Cap{cap}: {status} | "
                  f"Undershoot={result['undershoot_mV']:.1f}mV | "
                  f"Settling={result['settling_us']}µs")

    generate_report(all_results)
    supply.write("OUTP OFF")
    load.write("INP OFF")

if __name__ == "__main__":
    main()
