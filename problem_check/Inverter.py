analysis = simulator.operating_point()

# ---------- helpers ----------
def get_node_voltage(ana, *names):
    for n in names:
        try:
            return float(ana[n][0])
        except Exception:
            pass
    raise KeyError(f"Cannot find any of nodes: {names}. Available: {list(ana.nodes.keys())}")

def find_vin_vsource(circuit):
    cand = []
    for e in circuit.elements:
        name = str(e.name).lower()
        if not name.startswith("v"):
            continue
        pins = [str(pin.node).lower() for pin in e.pins]
        if "vin" in pins:
            cand.append(e.name)

    # Prefer a source whose name hints input, e.g. Vin/in
    pref = []
    for n in cand:
        nl = str(n).lower()
        if nl in ("vin", "vvin", "in", "vin_src", "v_in"):
            pref.append(n)
    if pref:
        return pref[0]
    if cand:
        return cand[0]
    return ""

# ---------- read Vdd / Vout / find Vin source ----------
try:
    vdd = get_node_voltage(analysis, "vdd", "Vdd", "VDD")
except Exception:
    vdd = 5.0  # fallback if Vdd node not present in OP print

try:
    # accept Vout name variants
    _ = get_node_voltage(analysis, "vout", "Vout", "VOUT")
except Exception as e:
    print("Verifier error:", e)
    import sys
    sys.exit(2)

vin_src = find_vin_vsource(circuit)
if not vin_src:
    print("Verifier error: cannot find a voltage source connected to Vin.")
    import sys
    sys.exit(2)

# ---------- test Vin=Vdd (expect Vout low) ----------
circuit.element(vin_src).dc_value = str(vdd)
sim2 = circuit.simulator()
ana2 = sim2.operating_point()
vout_low = get_node_voltage(ana2, "vout", "Vout", "VOUT")

# ---------- test Vin=0 (expect Vout high) ----------
circuit.element(vin_src).dc_value = "0"
sim3 = circuit.simulator()
ana3 = sim3.operating_point()
vout_high = get_node_voltage(ana3, "vout", "Vout", "VOUT")

# ---------- fairness thresholds based on Vdd ----------
vth = 0.5 * vdd
hi_th = 0.6 * vdd
lo_th = 0.4 * vdd
min_swing = 0.2 * vdd

import sys
if (vout_low <= lo_th) and (vout_high >= hi_th) and ((vout_high - vout_low) >= min_swing):
    print("The circuit functions correctly.\n")
    sys.exit(0)

print("The circuit does not function correctly.\n"
      f"Expected inversion with margin.\n"
      f"Vin=Vdd => Vout={vout_low:.3f} (want <= {lo_th:.3f})\n"
      f"Vin=0   => Vout={vout_high:.3f} (want >= {hi_th:.3f})\n"
      f"Swing={vout_high - vout_low:.3f} (want >= {min_swing:.3f})\n"
      "Please fix the wrong operating point.\n")
sys.exit(2)
