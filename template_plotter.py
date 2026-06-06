
import textwrap
import matplotlib
matplotlib.use('Agg')

PLOT_HEADER = """
import matplotlib.pyplot as plt
import numpy as np
import sys
import os
try:
    import seaborn as sns
    sns.set_theme(style="whitegrid", context="paper", font_scale=1.2)
    HAS_SEABORN = True
except ImportError:
    HAS_SEABORN = False

plt.rcParams.update({
    'figure.figsize': (8, 5),
    'lines.linewidth': 2.0,
    'axes.titlesize': 14,
    'axes.labelsize': 12,
    'xtick.labelsize': 10,
    'ytick.labelsize': 10,
    'legend.fontsize': 11,
    'legend.frameon': True,
    'legend.framealpha': 0.9,
    'savefig.dpi': 300,
    'savefig.bbox': 'tight',
})

def _save_pro_plot(save_path):
    try:
        os.makedirs(os.path.dirname(os.path.abspath(save_path)), exist_ok=True)
        if not save_path.lower().endswith(".png"):
            save_path += ".png"
        
        plt.tight_layout()
        plt.savefig(save_path)
        plt.close()
        print(f"[AnalogAgent] Professional waveform saved to: {save_path}")
    except Exception as e:
        print(f"[AnalogAgent] Error saving plot: {e}")

def _plot_generic(x_data, y_datas, x_label, y_label, title, save_path, x_scale='linear', y_scale='linear'):

    # y_datas: dict {'Label': data_array}
    plt.figure()
    
    colors = None
    if HAS_SEABORN:
        colors = sns.color_palette("deep")
    
    idx = 0
    for label, y_data in y_datas.items():
        color = colors[idx % len(colors)] if colors else None
        linestyle = '--' if 'in' in label.lower() else '-'
        linewidth = 1.5 if 'in' in label.lower() else 2.5
        alpha = 0.8 if 'in' in label.lower() else 1.0
        
        plt.plot(x_data, y_data, label=label, color=color, linestyle=linestyle, linewidth=linewidth, alpha=alpha)
        idx += 1
        
    plt.title(title, fontweight='bold')
    plt.xlabel(x_label, fontweight='bold')
    plt.ylabel(y_label, fontweight='bold')
    
    if x_scale == 'log': plt.xscale('log')
    if y_scale == 'log': plt.yscale('log')
    
    plt.grid(True, which="both", linestyle='--', alpha=0.5)
    plt.legend(loc='best')
    
    _save_pro_plot(save_path)
"""

AC_PLOT_TEMPLATE = """
# [Auto-Injected] AC Response Plotter
try:
    if 'frequency' in globals(): freqs = frequency
    elif 'frequencies' in globals(): freqs = frequencies
    elif 'analysis' in globals() and hasattr(analysis, 'frequency'): freqs = np.array(analysis.frequency)
    else: raise Exception("No frequency data found.")

    plot_node = None
    if 'node' in globals(): plot_node = node
    if plot_node is None:
        for element in circuit.elements:
            for pin in element.pins:
                if "vout" in str(pin.node).lower():
                    plot_node = str(pin.node); break
    
    if plot_node and 'analysis' in globals():
        vout_data = np.array(analysis[plot_node])
        gain_val = np.abs(vout_data) + 1e-15 
        gain_db = 20 * np.log10(gain_val)
        
        _plot_generic(
            x_data=freqs,
            y_datas={'Gain (dB)': gain_db},
            x_label='Frequency [Hz]',
            y_label='Gain [dB]',
            title=f'Frequency Response ({plot_node})',
            save_path="[FIGURE_PATH]",
            x_scale='log'
        )
except Exception as e:
    print(f"[AnalogAgent] Plotting failed: {e}")
"""

INVERTER_PLOT_TEMPLATE = """
# [Auto-Injected] DC Transfer Plotter
try:
    sim_plot = circuit.simulator()
    vin_src_name = None
    for element in circuit.elements:
        if "vin" in element.name.lower() and element.name.lower().startswith("v"):
            vin_src_name = element.name; break
            
    if vin_src_name:
        analysis_dc = sim_plot.dc(**{vin_src_name: slice(0, 5, 0.05)})
        vin_data = np.array(analysis_dc[vin_src_name])
        
        vout_node = None
        for element in circuit.elements:
            for pin in element.pins:
                if "vout" in str(pin.node).lower(): vout_node = str(pin.node); break
        
        if vout_node:
            vout_data = np.array(analysis_dc[vout_node])
            
            _plot_generic(
                x_data=vin_data,
                y_datas={'Vout': vout_data},
                x_label='Input Voltage [V]',
                y_label='Output Voltage [V]',
                title='Voltage Transfer Characteristic (VTC)',
                save_path="[FIGURE_PATH]"
            )
except Exception as e:
    print(f"[AnalogAgent] Plotting failed: {e}")
"""

CURRENT_MIRROR_PLOT_TEMPLATE = """
# [Auto-Injected] Current Mirror Plotter
try:
    if 'load_resistances' in globals() and 'currents' in globals():
        currents_ma = np.abs(np.array(currents)) * 1000 
        
        _plot_generic(
            x_data=load_resistances,
            y_datas={'I_out (mA)': currents_ma},
            x_label='Load Resistance [Ohm]',
            y_label='Output Current [mA]',
            title='Current Mirror Stability',
            save_path="[FIGURE_PATH]"
        )
except Exception as e:
    print(f"[AnalogAgent] Plotting failed: {e}")
"""

ADDER_SUBTRACTOR_PLOT_TEMPLATE = """
# [Auto-Injected] DC Sweep Plotter
try:
    sim_plot = circuit.simulator()
    v1_name = None
    v2_name = None
    for element in circuit.elements:
        if "vin1" in element.name.lower(): v1_name = element.name
        if "vin2" in element.name.lower(): v2_name = element.name
    if not v1_name: # Fallback
        for element in circuit.elements:
            if element.name.lower().startswith("v") and "1" in element.name: v1_name = element.name

    if v1_name:
        if v2_name: circuit.element(v2_name).dc_value = 2.5
        
        analysis_dc = sim_plot.dc(**{v1_name: slice(0, 5, 0.05)})
        vin1_data = np.array(analysis_dc[v1_name])
        
        vout_data = None
        if 'Vout' in analysis_dc.nodes: vout_data = np.array(analysis_dc['Vout']) 
        else:
            for node in analysis_dc.nodes.values():
                if 'out' in str(node).lower(): vout_data = np.array(node); break
        
        if vout_data is not None:
            label = f'Vout (Vin2=2.5V)' if v2_name else 'Vout'
            _plot_generic(
                x_data=vin1_data,
                y_datas={label: vout_data},
                x_label='Input Voltage 1 [V]',
                y_label='Output Voltage [V]',
                title='DC Transfer Characteristics',
                save_path="[FIGURE_PATH]"
            )
except Exception as e:
    print(f"[AnalogAgent] Plotting failed: {e}")
"""

def get_plot_code(task_type):
    code = PLOT_HEADER
    
    if task_type in ["Opamp", "Amplifier"]:
        code += AC_PLOT_TEMPLATE
    elif task_type == "Inverter":
        code += INVERTER_PLOT_TEMPLATE
    elif task_type == "CurrentMirror":
        code += CURRENT_MIRROR_PLOT_TEMPLATE
    elif task_type in ["Adder", "Subtractor"]:
        code += ADDER_SUBTRACTOR_PLOT_TEMPLATE
    
    return code

class TemplatePlotter:
    def __init__(self):
        pass

    def plot(self, code, task_id, save_dir, task_type):

        import subprocess
        import sys
        import os

        figure_path = os.path.join(save_dir, f"p{task_id}_waveform")
        
        plot_logic = get_plot_code(task_type)
        temp_plot_script = os.path.join(save_dir, "temp_plot_executor.py")
        
        with open(temp_plot_script, "w", encoding="utf-8") as f:
            f.write(code + plot_logic.replace("[FIGURE_PATH]", figure_path))
        
        try:
            subprocess.run([sys.executable, temp_plot_script], timeout=30, check=True)
            return figure_path + ".png"
        except Exception as e:
            print(f"[AnalogAgent] Plotting execution failed: {e}")
            return None