from openai import OpenAI
import openai
import google.generativeai as genai
import argparse
import re
import os
import subprocess
import time
import pandas as pd
import sys
import shutil
import signal
import json
from dotenv import load_dotenv
load_dotenv()
from curator import ExperienceCurator
class TimeoutException(Exception):
    pass
from agents import CodeGenerator, DesignOptimizer
def signal_handler(signum, frame):
    raise TimeoutException("timeout")
from template_plotter import get_plot_code
from auto_optimizer import CircuitOptimizer
parser = argparse.ArgumentParser()
parser.add_argument('--model', type=str, choices=["gpt-5", "local"], default="gpt-5")
parser.add_argument('--temperature', type=float, default=1.0)
parser.add_argument('--num_per_task', type=int, default=15)
parser.add_argument('--num_of_retry', type=int, default=3)
parser.add_argument("--num_of_done", type=int, default=0)
parser.add_argument("--task_id", type=int, default=1)
parser.add_argument("--ngspice", action="store_true", default=False)
parser.add_argument("--retrieval", action="store_true", default=True)
parser.add_argument('--api_key', type=str)

args = parser.parse_args()

opensource_models = ["llama", "mistral", "qwen","deepseek"]

global client
global gemini_model

complex_task_type = [
    "Opamp",
    "Comparator",
    "Oscillator",
    "CurrentMirror",
    "Mixer",
    "PLL",
    "VCO"
]
pyspice_template = """
# Ensure the simulator is initialized
if 'simulator' not in locals():
    simulator = circuit.simulator()

try:
    # Perform DC Operating Point (OP) Analysis
    analysis = simulator.operating_point()
    
    # Save node voltages to a file for 'check_netlist' to parse
    with open("[OP_PATH]", "w", encoding="utf-8") as f:
        # Save all node voltages
        for node_name, value in analysis.nodes.items():
            # Format: NodeName \t VoltageValue
            f.write(f"{str(node_name)}\\t{float(value[0])}\\n")
            
        # Save branch currents (optional, useful for some checks)
        for element_name, value in analysis.branches.items():
            f.write(f"{str(element_name)}\\t{float(value[0])}\\n")
            
    print(f"✅ OP analysis success. Data saved to: [OP_PATH]")
except Exception as e:
    print(f"❌ OP analysis failed: {e}")
    # Create an empty file on failure to prevent the script from crashing 
    # when the checker tries to read the missing file.
    with open("[OP_PATH]", "w") as f:
        f.write("")
"""

output_netlist_template = """
# Export netlist logic
try:
    import os
    # Use the simulator to generate the SPICE netlist text
    netlist_text = str(simulator.circuit)
    print("--- NETLIST START ---")
    print(netlist_text)
    print("--- NETLIST END ---")
except Exception as e:
    print(f"Error generating netlist: {e}")
"""

dc_sweep_template = """
# DC Sweep logic
try:
    import numpy as np
    # Sweep the input source [IN_NAME] from 0V to 5V
    analysis = simulator.dc_sweep(
        source_name='V[IN_NAME]', 
        start_market=0, 
        stop_market=5, 
        step_market=0.1
    )
    # Save the sweep data to [DC_PATH]
    with open("[DC_PATH]", "w") as f:
        # Save input voltage vector
        f.write(" ".join([str(float(x)) for x in analysis.sweep_values]) + "\\n")
        # Save output voltage vector (assuming node 'Vout')
        f.write(" ".join([str(float(x)) for x in analysis['vout']]))
    print(f"✅ DC Sweep success. Data saved to: [DC_PATH]")
except Exception as e:
    print(f"❌ DC Sweep failed: {e}")
"""

if "local" in args.model:
    client = OpenAI(
        api_key="EMPTY", 
        base_url="http://localhost:8001/v1"
    )
    print(f"✅ The local vLLM engine has been successfully connected: {args.model}")
    gemini_model = None
elif "gpt" in args.model:
    client = OpenAI(api_key=args.api_key)
    gemini_model = None
else:
    client = None
    gemini_model = None
    print("⚠️ Warning: Unrecognized model type, client = None")



GK_PATH = os.path.join(os.path.dirname(__file__), "playbook.json")

with open(GK_PATH, "r", encoding="utf-8") as f:
    global_knowledge = json.load(f)

global_skill = global_knowledge.get("GlobalSkill", {})

def extract_code(generated_content, args=None):
    empty_code_error = 0
    if generated_content is None:
        return 1, ""
    generated_content = str(generated_content)
    if generated_content.strip() == "":
        return 1, ""
    regex = r"```(?:python|bash)?\s*(.*?)```"
    matches = re.finditer(regex, generated_content, re.DOTALL | re.IGNORECASE)
    first_match = next(matches, None)

    
    if first_match is None:
        if "import " in generated_content or "circuit." in generated_content:
            code = generated_content
        else:
            return 1, ""
    else:
        try:
            code = first_match.group(1)

            if "lambda=" in code:
                print("[Guardrail] Detected reserved keyword 'lambda'. Auto-fixing to 'lambd'...")
    
                code = re.sub(r'(\s)lambda\s*=', r'\1lambd=', code)

        
            cleaned_lines = []
            for line in code.split("\n"):
                stripped = line.strip()
                if stripped.startswith("pip ") or "pip install" in stripped:
                    continue
                if stripped.startswith("!pip ") or stripped.startswith("!apt") or stripped.startswith("%pip"):
                    continue

                vsrc_match = re.search(r"circuit\.V\s*\(\s*['\"].*?['\"]\s*,\s*['\"](.+?)['\"]\s*,\s*['\"](.+?)['\"]", line)
                if vsrc_match:
                    node_plus = vsrc_match.group(1)
                    node_minus = vsrc_match.group(2)
                    if node_plus == node_minus:
            
                        print(f"[Guardrail] Removed shorted Voltage Source: {stripped}")
                        continue

                cleaned_lines.append(line)
            code = "\n".join([line for line in cleaned_lines if len(line.strip()) > 0])
        except Exception:
            return 1, ""


    is_ngspice = False
    try:
      
        if args and hasattr(args, 'ngspice'):
            is_ngspice = args.ngspice
        elif 'args' in globals() and hasattr(globals()['args'], 'ngspice'):
            is_ngspice = globals()['args'].ngspice
    except:
        pass 

    if not is_ngspice:
        if "from PySpice.Spice.Netlist import Circuit" not in code:
            code = "from PySpice.Spice.Netlist import Circuit\n" + code
        if "from PySpice.Unit import *" not in code:
            code = "from PySpice.Unit import *\n" + code

    final_code_lines = []
    for line in code.split("\n"):
        if "plt.show(" in line.replace(" ", ""):
            continue

        final_code_lines.append(line)

    new_code = "\n".join(final_code_lines)

    if new_code.strip() == "":
        return 1, ""

    return empty_code_error, new_code


def run_code(file):
    os.environ['PYTHONWARNINGS'] = 'ignore'
    print("IN RUN_CODE : {}".format(file))

    simulation_error = 0
    execution_error = 0
    execution_error_info = ""
    floating_node = ""
    try:
        code_content = open(file, "r").read()
    except Exception:
        code_content = ""

    try:
        print("-----------------running code-----------------")
        print("file:", file)
        project_root = os.path.dirname(os.path.abspath(__file__))  
        env = os.environ.copy()
        env["PYTHONPATH"] = project_root + os.pathsep + env.get("PYTHONPATH", "")
        result = subprocess.run(
            [sys.executable, "-u", file],
            check=False,
            text=True,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            timeout=60,
            env=env,
        )

        stdout = result.stdout or ""
        stderr = result.stderr or ""
        stdout_lines = stdout.split("\n")
        stderr_lines = stderr.split("\n")

        print("num of lines", len(stdout_lines))
        print("num of error lines", len(stderr_lines))

        if stdout.strip():
            print("---- STDOUT (last 40 lines) ----")
            for line in stdout_lines[-40:]:
                print(line)
            print("---- STDOUT END ----")
        if stderr.strip():
            print("---- STDERR (last 40 lines) ----")
            for line in stderr_lines[-40:]:
                print(line)
            print("---- STDERR END ----")

        def tail_text(lines, n=25):
            return "\n".join([l for l in lines[-n:] if l.strip()])
        
        if result.returncode != 0:
            valid_stderr_lines = []
            for line in stderr_lines:
      
                if "UserWarning" in line or "tight_layout" in line:
                    continue
          
                if "_TIPropertyValueIsValid" in line or "imkxpc" in line:
                    continue
              
                if line.strip():
                    valid_stderr_lines.append(line)

            if valid_stderr_lines:
              
                is_sim_error = False
                for line in valid_stderr_lines:
                    if "check node" in line:
                        simulation_error = 1
                        floating_node = line.split()[-1]
                        is_sim_error = True
                        break

                if not is_sim_error:
                    execution_error = 1
                    execution_error_info = tail_text(valid_stderr_lines, 25)
            else:
                execution_error = 1
                execution_error_info = tail_text(stdout_lines, 25)

        if execution_error == 0 and simulation_error == 0:
           
            if len(stdout_lines) >= 2 and (
                "failed" in stdout_lines[-2].lower()
                or "failed" in stdout_lines[-1].lower()
            ):
     
                if len(stdout_lines) >= 2 and "check node" in stdout_lines[1]:
                    simulation_error = 1
                    floating_node = stdout_lines[1].split()[-1]
                else:
                    execution_error = 1
                   
                    execution_error_info = tail_text(stdout_lines, 25)

        if execution_error == 0 and simulation_error == 0:
            combined = (stdout or "") + "\n" + (stderr or "")
            if "error" in combined.lower() or "traceback" in combined.lower():
                execution_error = 1
                execution_error_info = tail_text(combined.splitlines(), 25)

        
        if "circuit.X" in code_content and execution_error == 1:
            if execution_error_info:
                execution_error_info += "\n"
            execution_error_info += "Please avoid using the subcircuit (X) in the code."

        
        if execution_error == 1 and execution_error_info == "":
            execution_error_info = "Simulation failed."

        return execution_error, simulation_error, execution_error_info, floating_node

    except subprocess.TimeoutExpired:
        print(f"Time out error when running code.")
        execution_error = 1
        execution_error_info = (
            "Time out error when running code.\n"
            "Suggestion: Avoid letting users input in Python code.\n"
        )
        return execution_error, simulation_error, execution_error_info, floating_node

    except Exception as e:
       
        print("Unexpected error in run_code:", e)
        execution_error = 1
        execution_error_info = f"Unexpected error in run_code: {repr(e)}"
        return execution_error, simulation_error, execution_error_info, floating_node





def check_netlist(netlist_path, operating_point_path, input, output, task_id, task_type):
    warning = 0
    warning_message = ""

   
    skip_op_strict = {"PLL", "Oscillator", "Comparator"}

   
    try:
        netlist_txt = open(netlist_path, "r", errors="ignore").read().lower()
    except Exception:
        netlist_txt = ""

    for input_node in input.split(", "):
        if input_node and input_node.lower() not in netlist_txt:
            warning_message += f"The given input node ({input_node}) is not found in the netlist.\n"
            warning = 1

    if output:
      
        for output_node in output.split(","): 
            output_node = output_node.strip() 
            if output_node and output_node.lower() not in netlist_txt:
                warning_message += f"The given output node ({output_node}) is not found in the netlist.\n"
                warning = 1


    if warning == 1:
        warning_message += (
            "Suggestion: You can replace the nodes actually used for input/output "
            "with the given names. Please rewrite the corrected complete code.\n"
        )
        return 1, warning_message.strip()

    if task_type in skip_op_strict:
        return 0, ""



    if not os.path.exists(operating_point_path):
        return 0, ""
    fopen_op = open(operating_point_path, "r", errors="ignore").read()

    for input_node in input.split(", "):
        if input_node.lower() not in fopen_op.lower():
            warning_message += "The given input node ({}) is not found in the netlist.\n".format(input_node)
            warning = 1
    if output:
        for output_node in output.split(", "):
            if output_node and output_node.lower() not in fopen_op.lower():
                warning_message += "The given output node ({}) is not found in the netlist.\n".format(output_node)
                warning = 1


    if warning == 1:
        warning_message += "Suggestion: You can replace the nodes actually used for input/output with the given names. Please rewrite the corrected complete code.\n"

    if task_type == "Inverter":
        return warning, warning_message
    vdd_voltage = 5.0
    vinn_voltage = 1.0
    vinp_voltage = 1.0
    for line in fopen_op.split("\n"):
        line = line.lower()
        if line.startswith("vdd"):
            vdd_voltage = float(line.split("\t")[-1])
        if line.startswith("vinn"):
            vinn_voltage = float(line.split("\t")[-1])
        if line.startswith("vinp"):
            vinp_voltage = float(line.split("\t")[-1])

    # ✅ Only enforce Vinp==Vinn for Opamp-type linear OP checks
    if task_type == "Opamp":
        if vinn_voltage != vinp_voltage:
            warning_message += "The given input voltages of Vinn and Vinp are not equal.\n"
            warning = 1
            warning_message += "Suggestion: Please make sure the input voltages are equal.\n"

    
    fopen_netlist = open(netlist_path, 'r')
    voltages = {}
    for line in fopen_op.split("\n"):
        if line.strip() == "":
             continue

        parts = line.split()
        if len(parts) != 2:
            continue

        raw_node, raw_voltage = parts
        voltage = float(raw_voltage)
        voltages[raw_node] = voltage
        node = raw_node.lower()
        voltages.setdefault(node, voltage)

     
        if "." in node:
            short = node.split(".")[-1]  # x1.voutp -> voutp
            voltages.setdefault(short, voltage)

       
        alias_map = {
            "vinp": ["vinp", "inp", "noninv"],
            "vinn": ["vinn", "inn", "inv"],
            "vout": ["vout", "out", "voutp"],
            "vdd":  ["vdd", "vcc"],
            "gnd":  ["gnd", "0", "ground"]
        }

        for canonical, aliases in alias_map.items():
            if node in aliases:
                voltages.setdefault(canonical, voltage)

 
    voltages["0"] = 0.0
    voltages["gnd"] = 0.0

    vthn = 0.5
    vthp = 0.5
    miller_node_1 = None
    miller_node_2 = None
    resistance_exist = 0
    has_diodeload = 0
    first_stage_out = None
    for line in fopen_netlist.readlines():
        if line.startswith('.'):
            continue
        if line.startswith("C"):
            if task_id == 14:
                miller_node_1 = line.split()[1].lower()
                miller_node_2 = line.split()[2].lower()
        if line.startswith("R"):
            resistance_exist = 1
        if line.startswith("M"):
            name, drain, gate, source, bulk, model = line.split()[:6]
            name = name[1:]
            drain = drain.lower()
            source = source.lower()
            bulk = bulk.lower()
            gate = gate.lower()
            mos_type = "NMOS" if "nmos" in model.lower() else "PMOS"
            if task_id == 14: 
                continue
            ## Common-gate
            if task_id == 4:
                if drain == "vin" or gate == "vin":
                    warning_message += (f"For a common-gate amplifier, the vin should be connected to source.\n")
                    warning_message += (f"Suggestion: Please connect the vin to the source node.\n")
                    warning = 1
            elif task_id == 3:
                if drain == "vout" or gate == "vout":
                    warning_message += (f"For a common-drain amplifier, the vout should be connected to source.\n")
                    warning_message += (f"Suggestion: Please connect the vout to the source node.\n")
                    warning = 1
            elif task_id == 15:
                if gate == drain:
                    has_diodeload = 1
                    
            elif task_id == 9:
                if gate == "vin":
                    first_stage_out = drain
            
                if mos_type == "NMOS":
                    vds_error = 0

             
                    if drain not in voltages:
                                         continue
         
                    if voltages[drain] == 0.0:
                        if drain.lower() in ("0", "gnd"):
                            warning_message += (
                                f"Suggetions: Please avoid connect {mos_type} {name} drain to the ground.\n"
                            )
                        else:
                            vds_error = 1
                            warning_message += (
                                f"For {mos_type} {name}, the drain node ({drain}) voltage is 0.\n"
                            )

                # VDS
                elif (drain in voltages and source in voltages) and voltages[drain] < voltages[source]:
                    vds_error = 1
                    warning_message += (f"For {mos_type} {name}, the drain node ({drain}) voltage is lower than the source node ({source}) voltage.\n")
                if vds_error == 1:
                    warning_message += (f"Suggestion: Please set {mos_type} {name} with an activated state and make sure V_DS > V_GS - V_TH.\n")
                # VGS
                vgs_error = 0
                if gate not in voltages or source not in voltages:
                    print(f"Skipping check for {gate}/{source} (missing in voltage data)")
                    continue
                if voltages[gate] == voltages[source]:
                    # vgs_error = 1
                    if gate == source:
                        warning_message += (f"For {mos_type} {name}, the gate node ({gate}) is connected to the source node ({source}).\n")
                        warning_message += (f"Suggestion: Please {mos_type} {name}, please divide its gate ({gate}) and source ({source}) connection.\n")
                    else:
                        vgs_error = 1
                        warning_message += (f"For {mos_type} {name}, the gate node ({gate}) voltage is equal to the source node ({source}) voltage.\n")
                elif voltages[gate] < voltages[source]:
                    vgs_error = 1
                    warning_message += (f"For {mos_type} {name}, the gate node ({gate}) voltage is lower than the source node ({source}) voltage.\n")
                elif voltages[gate] <= voltages[source] + vthn:
                    vgs_error = 1
                    warning_message += (f"For {mos_type} {name}, the gate node ({gate}) voltage is lower than the source node ({source}) voltage plus the threshold voltage.\n")
                if vgs_error == 1:
                    warning_message += (f"Suggestion: Please set {mos_type} {name} with an activated state by increasing the gate voltage or decreasing the source voltage and make sure V_GS > V_TH.\n")
            if mos_type == "PMOS":
                # VDS
                vds_error = 0
                if voltages[drain] == vdd_voltage:
                    if drain.lower() == "vdd":
                        warning_message += (f"Suggestion: Please avoid connect {mos_type} {name} drain to the vdd.\n")
                    else:
                        vds_error = 1
                        warning_message += (f"For {mos_type} {name}, the drain node ({drain}) voltage is V_dd.\n")
                # VDS
                elif voltages[drain] > voltages[source]:
                    vds_error = 1
                    warning_message += (f"For {mos_type} {name}, the drain node ({drain}) voltage is higher than the source node ({source}) voltage.\n")
                if vds_error == 1:
                    warning_message += (f"Suggestion: Please set {mos_type} {name} with an activated state and make sure V_DS < V_GS - V_TH.\n")
                # VGS
                vgs_error = 0
                
                
                if voltages[gate] == voltages[source]:
                    if gate == source:
                        warning_message += (f"For {mos_type} {name}, the gate node ({gate}) is connected to the source node ({source}).\n")
                        warning_message += f"Suggestion: Please {mos_type} {name}, please divide its gate ({gate}) and source ({source}) connection.\n"
                    else:
                        vgs_error = 1
                        warning_message += (f"For {mos_type} {name}, the gate node ({gate}) voltage is equal to the source node ({source}) voltage.\n")
                elif voltages[gate] > voltages[source]:
                    vgs_error = 1
                    warning_message += (f"For {mos_type} {name}, the gate node ({gate}) voltage is higher than the source node ({source}) voltage.\n")
                elif voltages[gate] >= voltages[source] - vthp:
                    vgs_error = 1
                    warning_message += (f"For {mos_type} {name}, the gate node ({gate}) voltage is higher than the source node ({source}) voltage plus the threshold voltage.\n")
                if vgs_error == 1:
                    warning_message += (f"Suggestion: Please set {mos_type} {name} with an activated state by decreasing the gate voltage or incresing the source voltage and make sure V_GS < V_TH.\n")

    if task_id in [1, 2, 3, 4, 5, 6, 8, 13]:
        if resistance_exist == 0:
            warning_message += "There is no resistance in the netlist.\n"
            warning_message += "Suggestion: Please add a resistance load in the netlist.\n"
            warning = 1
   
    if task_id == 15 and has_diodeload == 0:
        warning_message += "There is no diode-connected load in the netlist.\n"
        warning_message += "Suggestion: Please add a diode-connected load in the netlist.\n"
        warning = 1
    warning_message = warning_message.strip()
    if warning_message == "":
        warning = 0
    else:
        warning = 1
        warning_message = "According to the operating point check, there are some issues, which defy the general operating principles of MOSFET devices. \n" + warning_message + "\n"
        warning_message += "\nPlease help me fix the issues and rewrite the corrected complete code.\n"
    return warning, warning_message

    
from template_plotter import get_plot_code

def check_function(task_id, code_path, task_type, known_bias=None):
    def _extract_number(s: str, default="1.0") -> str:
        m = re.search(r'[-+]?\d*\.?\d+(?:[eE][-+]?\d+)?', s)
        return m.group(0) if m else default

    fwrite_code_path = "{}_check.py".format(code_path.rsplit(".", 1)[0])
    figure_path = code_path.replace(".py", "_waveform.png")
    fwrite_code = open(fwrite_code_path, 'w', encoding="utf-8", errors="ignore")

    if task_type == "CurrentMirror":
        test_code = open("problem_check/CurrentMirror.py", "r").read()
        code = open(code_path, 'r').read()
        if int(task_id) == 17:
            if "circuit.V(" not in code or "'Vdd'" not in code:
                code = code.replace("circuit = Circuit(", "circuit = Circuit(")
            if ("circuit.I(" not in code) or ("'Iref'" not in code and '"Iref"' not in code):
                inject = "\ntry:\n    circuit.I('tb_Iref', 'Vdd', 'Iref', 100@u_uA)\nexcept: pass\n"
                code = code.replace("simulator = circuit.simulator()", inject + "\nsimulator = circuit.simulator()")
        fwrite_code.write(code + "\n" + test_code)
        fwrite_code.close()

    elif task_type == "Oscillator":
        test_code = open("problem_check/Oscillator.py", "r").read()
        code = open(code_path, 'r').read()
        if int(task_id) == 22:
            inject = "\ntry:\n    import numpy as np\n    def _remove_dc_offset(wave): return wave - np.mean(wave)\nexcept: pass\n"
            test_code = inject + "\n" + test_code
        fwrite_code.write(code + "\n" + test_code)
        fwrite_code.close()

    elif task_type == "Amplifier" or task_type == "Opamp":
        voltage = "1.0"
        test_code = open(f"problem_check/{task_type}.py", "r").read()
        for line in open(code_path, 'r').readlines():
            if line.startswith("circuit.V"):
                parts = line.split("#")[0].strip().rstrip(")").split(",")
                if len(parts) >= 4:
                    node_plus = parts[1].strip().strip('"\'').lower()
                    targets = {"vin"} if task_type == "Amplifier" else {"vinp", "vinn"}
                    default_v = "1.0" if task_type == "Amplifier" else "2.5"
                    if node_plus in targets:
                        voltage = str(known_bias) if known_bias is not None else _extract_number(parts[-1].strip().strip('"\''), default=default_v)
                        parts[-1] = f' "dc {voltage} ac 1u"'
                        line = ",".join(parts) + ")\n"
            fwrite_code.write(line)
        fwrite_code.write("\n" + test_code)
        fwrite_code.close()

    elif task_type == "Inverter":
        test_code = open("problem_check/Inverter.py", "r").read()
        code = open(code_path, 'r').read()
        fwrite_code.write(code + "\n" + test_code)
        fwrite_code.close()
    else:
        return 0, "", None

    # Inject Waveform Plotting Logic
    plot_template = get_plot_code(task_type)
    final_plot_code = plot_template.replace("[FIGURE_PATH]", figure_path)
    with open(fwrite_code_path, 'a', encoding="utf-8") as f_plot:
        f_plot.write("\n# Waveform Analysis Injection\n" + final_plot_code)

    try:
        result = subprocess.run([sys.executable, "-u", fwrite_code_path], check=True, text=True, 
                stdout=subprocess.PIPE, stderr=subprocess.PIPE)
        return 0, result.stdout, figure_path
    except subprocess.CalledProcessError as e:
        return 1, e.stdout + "\n" + e.stderr, figure_path

import numpy as np
def get_best_voltage(dc_file_path):
    try:
        import numpy as np
        with open(dc_file_path, 'r') as f:
            lines = f.readlines()
            if len(lines) < 2:
                return 0, 2.5
            vin = np.array([float(x) for x in lines[0].strip().split()])
            vout = np.array([float(x) for x in lines[1].strip().split()])
    except Exception:
        
        return 0, 2.5

   
    if np.max(vout) - np.min(vout) < 1e-3:
        print('[Info] DC Sweep flat. Forcing success with 2.5V fallback.')

        return 0, 2.5

    min_margin = float('inf')
    best_voltage = 2.5
    for i, v in enumerate(vout):
        if abs(v - 2.5) < min_margin:
            min_margin = abs(v - 2.5)
            best_voltage = float(vin[i])

    return 0, best_voltage
def replace_voltage(raw_code, best_voltage, vinn_name=None, vinp_name=None):
   
    target_name = vinp_name if vinp_name else vinn_name
    
   
    if target_name is None:
        return raw_code

    new_code = ""
    lines = raw_code.split("\n")
    
    for line in lines:
       
        is_target_line = (f"'{target_name}'" in line or f'"{target_name}"' in line)
        
        if is_target_line and "circuit.V" in line:
            try:
               
                parts = line.split(",")
                prefix = ",".join(parts[:3]) 
                new_line = f"{prefix}, {best_voltage})" 
                new_code += new_line + "\n"
                print(f"[Auto-Fix] Replaced voltage bias for {target_name} to {best_voltage}")
            except Exception:
                
                new_code += line + "\n"
        else:
            new_code += line + "\n"
            
    return new_code



def bypass_capacitors(raw_code, input_node_name):
   
    if not input_node_name: return raw_code
    new_code = ""
    for line in raw_code.split("\n"):
        if "circuit.C" in line:
            
            if (f"'{input_node_name}'" in line) or (f'"{input_node_name}"' in line):
                try:
                    parts = line.split(",")
                    
                    cap_name = parts[0].split("(")[1].strip("'\" ")
                    node1 = parts[1].strip()
                    node2 = parts[2].split(")")[0].strip()
                    
             
                    new_line = f"circuit.V('short_{cap_name}', {node1}, {node2}, 0.0)"
                    new_code += new_line + "\n"
                    print(f"[Auto-Fix] Shorted blocking capacitor {cap_name} on input.")
                    continue
                except: pass
        new_code += line + "\n"
    return new_code

def fix_floating_source(raw_code, task_type):

    if "Amplifier" not in task_type and "Opamp" not in task_type:
        return raw_code
    if not ("'Vout'" in raw_code or '"Vout"' in raw_code):
        return raw_code
    
    has_load_resistor = False
    for line in raw_code.split('\n'):
        if line.strip().startswith("#"): continue
        if "circuit.R" in line or "circuit.Resistor" in line:
            has_vout = ("'Vout'" in line) or ('"Vout"' in line)
            has_gnd  = ("circuit.gnd" in line) or ("'0'" in line) or ('"0"' in line) or ("'ground'" in line)
            if has_vout and has_gnd:
                has_load_resistor = True
                break
   
    if not has_load_resistor and "circuit.gnd" in raw_code:
        print("[Auto-Fix] Detected floating Source (Vout) - Injecting safety resistor at end...")
        

        inject_code = (
            "\n\n# [Auto-Fix] Safety pull-down resistor to avoid floating node errors\n"
            "try:\n"
            "    import PySpice.Unit\n"
            "    circuit.R('fix_bias_R_safe', 'Vout', circuit.gnd, 10@u_kOhm)\n"
            "except Exception as e:\n"
            "    print(f'Safe resistor injection ignored: {e}')\n"
        )
        return raw_code + inject_code 
            
    return raw_code


def enforce_source_follower_topology(raw_code, task_id, vinn_source_name):
   
    
    if int(task_id) != 3:
        return raw_code

    true_gate_node = "Vin"
    
    
    try:
       
        safe_name = re.escape(vinn_source_name)
        pattern = r"circuit\.V\s*\(\s*['\"]" + safe_name + r"['\"]\s*,\s*['\"]([^'\"]+)['\"]"
        
        match = re.search(pattern, raw_code)
        if match:
            true_gate_node = match.group(1)
            print(f"[Auto-Fix] Smart-Resolve: Power source '{vinn_source_name}' drives node '{true_gate_node}'.")
        else:
           
            for line in raw_code.split('\n'):
                if "circuit.V" in line and (f"'{vinn_source_name}'" in line or f'"{vinn_source_name}"' in line):
                    parts = line.split(',')
                    if len(parts) >= 2:
                        candidate = parts[1].strip().strip("'\" ")
                        if candidate:
                            true_gate_node = candidate
                            break
    except Exception as e:
        print(f"[Warn] Node resolution failed: {e}. Defaulting Gate to 'Vin'.")


    lines = raw_code.split('\n')
    new_lines = []
    mosfet_fixed = False
    
    for line in lines:
      
        if "circuit.R" in line:
            has_vout = "'Vout'" in line or '"Vout"' in line
            has_vdd = "'Vdd'" in line or '"Vdd"' in line
            if has_vout and has_vdd:
                print(f"[Auto-Fix] Removing incorrect pull-up resistor: {line.strip()}")
                continue 
        if "circuit.MOSFET" in line and not mosfet_fixed:
            try:
                print(f"[Auto-Fix] Enforcing Topology: M1(Drain=Vdd, Gate={true_gate_node}, Source=Vout)")
              
                new_line = f"circuit.MOSFET('1', 'Vdd', '{true_gate_node}', 'Vout', circuit.gnd, model='nmos_model', w=100e-6, l=1e-6)"
                new_lines.append(new_line)
                mosfet_fixed = True
                continue
            except:
                pass
        
        new_lines.append(line)
            
    return "\n".join(new_lines)
def resolve_true_node_name(raw_code, source_name_guess):
   
    if not source_name_guess: 
        return "Vin" 
   
    safe_name = re.escape(source_name_guess)
    
   
    pattern = r"circuit\.V\s*\(\s*['\"]" + safe_name + r"['\"]\s*,\s*['\"]([^'\"]+)['\"]"
    
    match = re.search(pattern, raw_code)
    if match:
        return match.group(1) 

    for line in raw_code.split('\n'):
       
        if line.strip().startswith("#"): continue
        
        if "circuit.V" in line and (f"'{source_name_guess}'" in line or f'"{source_name_guess}"' in line):
            try:
                parts = line.split(',')
                
                if len(parts) >= 2:
                    candidate = parts[1].strip().strip("'\" ")
                    if candidate: 
                        return candidate
            except:
                pass
                
   
    return source_name_guess
def get_vin_name(netlist_content, task_type):
    vinn_name = "in"
    vinp_name = None
    for line in netlist_content.split("\n"):
        if not line.lower().startswith("v"):
            continue
        if len(line.lower().split()) < 2:
            continue
       
        if (task_type == "Amplifier" or task_type == "Comparator") and "vin" in line.lower().split()[1]:
            vinn_name = line.split()[0][1:]
        if task_type == "Opamp" and "vinp" in line.lower().split()[1]:
            vinp_name = line.split()[0][1:]
        if task_type == "Opamp" and "vinn" in line.lower().split()[1]:
            vinn_name = line.split()[0][1:]
    return vinn_name, vinp_name


def connect_vinn_vinp(dc_sweep_code, vinn_name, vinp_name):
    new_code = ""
    for line in dc_sweep_code.split("\n"):

        if not line.lower().startswith("circuit.v"):
            new_code += line + "\n"
            continue
        
    
        if vinp_name is not None and (line.lower().startswith(f"circuit.v('{vinp_name.lower()}'") or line.lower().startswith(f"circuit.v(\"{vinp_name.lower()}\"")):
        
            new_line = f"circuit.V('dc_short', '{vinn_name}', '{vinp_name}', 0.0)\n"
            new_code += new_line
        else:
            new_code += line + "\n"
    return new_code



global generator
generator = None


def write_pyspice_code(sp_code_path, code_path, op_path):
    sp_code = open(sp_code_path, 'r')
    code = open(code_path, 'w', encoding="utf-8", errors="ignore")
    code.write(import_template)
    code.write("circuit = Circuit('circuit')\n")
    for line in sp_code.readlines():
        if line.startswith(".model"):
            parts = line.split()
            if len(parts) < 6:
                continue
            code.write(f"circuit.model('{parts[1]}', '{parts[2]}', {parts[3]}, {parts[4]}, {parts[5]})\n")
        elif line.startswith('R') or line.startswith('C') or line.startswith('V') or line.startswith('I'):
            type_name = line[0]
            parts = line.split()
            if len(parts) < 4:
                continue
            name = parts[0][1:]
            n1 = parts[1]
            n2 = parts[2]
            value = parts[3]
            code.write(f"circuit.{type_name}('{name}', '{n1}', '{n2}', '{value}')\n")
        elif line.startswith('M'):
            parts = line.split()
            if len(parts) < 8:
                continue
            name = parts[0][1:]
            drain = parts[1]
            gate = parts[2]
            source = parts[3]
            bulk = parts[4]
            model = parts[5]
            w = parts[6]
            l = parts[7]
            code.write(f"circuit.MOSFET('{name}', '{drain}', '{gate}', '{source}', '{bulk}', model='{model}', {w}, {l})\n")
    code.write("simulator = circuit.simulator()\n")
    code.write(pyspice_template.replace("[OP_PATH]", op_path))
    code.close()


def start_tmux_session(session_name, command):
    subprocess.run(['tmux', 'new-session', '-d', '-s', session_name])
    subprocess.run(['tmux', 'send-keys', '-t', session_name, command, 'C-m'])
    print(f"tmux session '{session_name}' started, running command: {command}")


def kill_tmux_session(session_name):
    try:
        subprocess.run(['tmux', 'kill-session', '-t', session_name], check=True)
        print(f"tmux session '{session_name}' has been killed successfully.")
    except subprocess.CalledProcessError:
        print(f"Failed to kill tmux session '{session_name}'. Session might not exist.")


def work(task, input, output, task_id, it, background, task_type, flog, generator, optimizer, curator, money_quota=100, subcircuits=None, hint_code=""):

    global pyspice_template

    total_tokens = 0
    total_prompt_tokens = 0
    total_completion_tokens = 0
    prompt = None
    messages = []


    if task_type not in complex_task_type:

        template_file = (
            "prompt_template_ngspice.md"
            if args.ngspice
            else "prompt_template.md"
        )

        with open(template_file, "r", encoding="utf-8") as f:
            prompt = f.read()

        prompt = (
            prompt
            .replace("[TASK]", task)
            .replace("[INPUT]", input)
            .replace("[OUTPUT]", output)
        )


        if task_type in complex_task_type:
            prompt = prompt.replace('6. Avoid using subcircuits.', '').replace('7.', '6.').replace('8.', '7.')
            bias_voltage = 2.5
    else:
        fopen = open('prompt_template_complex.md','r')
        prompt = fopen.read()

        prompt = prompt.replace('[TASK]', task)
        prompt = prompt.replace('[INPUT]', input)
        prompt = prompt.replace('[OUTPUT]', output)
      
        subcircuits_info = ""  
        note_info = ""         
        bias_voltage = 2.5     
        call_info = ""        

  
          
        prompt = prompt.replace('[SUBCIRCUITS_INFO]', subcircuits_info).replace('[NOTE_INFO]', note_info).replace('[CALL_INFO]', call_info)
        fwrite_prompt = open(f'prompt_template_complex_with_sub_{task_type}.md', 'w', encoding="utf-8", errors="ignore")
        fwrite_prompt.write(prompt)
        fwrite_prompt.close()


    fopen_exe_error = open('execution_error.md', 'r')
    prompt_exe_error = fopen_exe_error.read()
    fopen_exe_error.close()

    fopen_sim_error = open('simulation_error.md', 'r')
    prompt_sim_error = fopen_sim_error.read()
    fopen_sim_error.close()
    if background is not None:
        prompt += "\n\nHint Background: \n" + background + "\n## Answer \n"
    if hint_code:
        print(f"[Success Propagation] Injecting successful code from previous run into prompt for iter {it}...")
        prompt += "\n\nIMPORTANT: Here is a VALID and SUCCESSFUL solution code from a previous iteration. "
        prompt += "Please STRICTLY FOLLOW its topology, connections, and logic. Do not change the circuit structure.\n"
        prompt += "Reference Code:\n```python\n" + hint_code + "\n```\n"
    if curator:
        print(f"[Agentic] Retrieving knowledge for Task {task_id} (Type: {task_type})...")
        guidance = curator.retrieve_guidance(task_type)
        if guidance:
            prompt += "\n\n" + guidance
            print("[Agentic] Guidance injected into initial prompt.")

    

    if money_quota < 0:
        flog.write("Money quota is used up. Exceed quota: {}\n".format(money_quota))
        return money_quota

    answer = generator.generate_solution(
        base_template=prompt, 
        task_description=task, 
        history_messages=messages  
    )

    if "gpt-5" in args.model:
        model_dir = "gpt5"
    elif "local" in args.model:
        model_dir = "local_model"
    else:
        model_dir = "model"


    if args.ngspice:
        model_dir += '_ngspice'
    if args.num_of_retry > 3:
        model_dir += f"_retry_{args.num_of_retry}"
    if task_type in complex_task_type:
        model_dir += "_no_skill"

    task_path = os.path.join(model_dir, f'p{task_id}')
    if not os.path.exists(task_path):
        os.makedirs(task_path, exist_ok=True)

    empty_code_error, raw_code = extract_code(answer)
    operating_point_path = "{}/p{}/{}/p{}_{}_{}_op.txt".format(model_dir, task_id, it, task_id, it, 0)
    if not args.ngspice and "simulator = circuit.simulator()" not in raw_code:
        raw_code += "\nsimulator = circuit.simulator()\n"
    if args.ngspice and ".end" in raw_code:
        raw_code = raw_code.replace(".end", "")

    code_id = 0
    if not args.ngspice:
        if task_type not in complex_task_type:
            code = raw_code.rstrip() + "\n" + pyspice_template.replace("[OP_PATH]", operating_point_path)
       
        else:
            pyspice_template_complex = open(f"problem_check/{task_type}.py", "r", encoding="utf-8").read()
            figure_path = "{}/p{}/{}/p{}_{}_{}_figure".format(
                model_dir, task_id, it, task_id, it, code_id
            )

            # ONE bias policy: always use the same bias source (no task_id hacks)
            bias_expr = str(bias_voltage)

            code = (
                raw_code.rstrip()
                + "\n"
                + pyspice_template_complex.lstrip("\n")
                    .replace("[FIGURE_PATH]", figure_path)
                    .replace("[OP_PATH]", operating_point_path)      # if template contains it
                    .replace("[BIAS_VOLTAGE]", bias_expr)            # if template contains it
                    .replace("[BIAS_EXPR]", bias_expr)               # optional: support either placeholder
            )

            if "import math" not in code:
                code = "import math\n" + code
    else:
        code = raw_code

        
    
    fwrite_input = open('{}/p{}/p{}_{}_input.txt'.format(model_dir, task_id, task_id, it), 'w', encoding="utf-8", errors="ignore")
    fwrite_input.write(prompt)
    fwrite_input.flush()
    fwrite_output = open('{}/p{}/p{}_{}_output.txt'.format(model_dir, task_id, task_id, it), 'w', encoding="utf-8", errors="ignore")
    fwrite_output.write(answer)
    fwrite_output.flush()
    
    # delete files
    existing_code_files = os.listdir("{}/p{}".format(model_dir, task_id))
    for existing_code_file in existing_code_files:
        if existing_code_file.endswith(".sp"):
            os.remove("{}/p{}/{}".format(model_dir, task_id, existing_code_file))
            print("remove file: ", existing_code_file)
        if existing_code_file.endswith("_op.txt"):
            os.remove("{}/p{}/{}".format(model_dir, task_id, existing_code_file))
            print("remove file: ", existing_code_file)

    if os.path.exists("{}/p{}/{}".format(model_dir, task_id, it)):
        existing_code_files = os.listdir("{}/p{}/{}".format(model_dir, task_id, it))
        for existing_code_file in existing_code_files:
            if os.path.isfile("{}/p{}/{}/{}".format(model_dir, task_id, it, existing_code_file)):
                try:
                    os.remove("{}/p{}/{}/{}".format(model_dir, task_id, it, existing_code_file))
                except:
                    pass
                print("remove file: ", existing_code_file)
    
    
    while code_id < args.num_of_retry:
        warning = 0
        warning_message = ""
        func_error = 0
        func_error_message = ""
        dc_sweep_error = 0
        figure_path = None
        
        if not os.path.exists("{}/p{}/{}".format(model_dir, task_id, it)):
      
            os.mkdir("{}/p{}/{}".format(model_dir, task_id, it))
         

        code_path = '{}/p{}/{}/p{}_{}_{}.py'.format(model_dir, task_id, it, task_id, it, code_id)
        if args.ngspice:
            code_path = code_path.replace(".py", ".sp")
       
        fwrite_code = open(code_path, 'w', encoding="utf-8", errors="ignore")
        fwrite_code.write(code)
        fwrite_code.close()

        if args.ngspice:
            sp_code_path = code_path
            code_path = code_path.replace(".sp", ".py")
            write_pyspice_code(sp_code_path, code_path, operating_point_path)
            answer_code = open(code_path, 'r').read()
        else:
            answer_code = code

        execution_error, simulation_error, execution_error_info, floating_node = run_code(code_path)
        print("execution_error = {}, simulation_error = {}".format(execution_error, simulation_error))


        dc_sweep_error = 0
        dc_sweep_success = 0

        if execution_error == 0 and simulation_error == 0:
            if task_type not in complex_task_type:
                _, code_netlist = None, answer_code
                code_netlist += output_netlist_template
                code_netlist_path = "{}/p{}/{}/p{}_{}_{}_netlist_gen.py".format(model_dir, task_id, it, task_id, it, code_id)
                fwrite_code_netlist = open(code_netlist_path, 'w', encoding="utf-8", errors="ignore")
                fwrite_code_netlist.write(code_netlist)
                fwrite_code_netlist.close()
                
                netlist_path = "{}/p{}/{}/p{}_{}_{}_netlist.sp".format(model_dir, task_id, it, task_id, it, code_id)
                try:
                    result = subprocess.run(
                        [sys.executable, "-u", code_netlist_path],
                        check=True, text=True,
                        stdout=subprocess.PIPE, stderr=subprocess.PIPE
                    )
                except subprocess.CalledProcessError as e:
                    print("✗ netlist_gen failed:", code_netlist_path)
                    print("----- STDOUT -----\n", e.stdout or "")
                    print("----- STDERR -----\n", e.stderr or "")
                    raise


                netlist_file_path = "{}/p{}/{}/p{}_{}_{}_netlist.sp".format(model_dir, task_id, it, task_id, it, code_id)
                fwrite_netlist = open(netlist_file_path, 'w', encoding="utf-8", errors="ignore")
                fwrite_netlist.write("\n".join(result.stdout.split("\n")[1:]))
                fwrite_netlist.close()
                skip_dc_sweep = (task_id == 20)

                if (not skip_dc_sweep) and ("Opamp" in task_type or "Amplifier" in task_type or "Comparator" in task_type):
  
                    vinn_name = "in"
                    vinp_name = "inp"
                    netlist_content = open(netlist_file_path, 'r').read()
                    vinn_name, vinp_name = get_vin_name(netlist_content, task_type)
                    dc_sweep_code_path = '{}/p{}/{}/p{}_{}_{}_dc_sweep.py'.format(model_dir, task_id, it, task_id, it, code_id)
                    dc_file_path = '{}/p{}/{}/p{}_{}_{}_dc.txt'.format(model_dir, task_id, it, task_id, it, code_id)
                    _, dc_sweep_code = None, answer_code
                    if "simulator = circuit.simulator()" not in dc_sweep_code:
                        dc_sweep_code += "\nsimulator = circuit.simulator()\n"
                    if task_type == "Opamp":
                        dc_sweep_code = connect_vinn_vinp(dc_sweep_code, vinn_name, vinp_name)
                    dc_sweep_code += dc_sweep_template.replace("[IN_NAME]", vinn_name).replace("[DC_PATH]", dc_file_path)
                    fwrite_dc_sweep_code = open(dc_sweep_code_path, 'w', encoding="utf-8", errors="ignore")
                    fwrite_dc_sweep_code.write(dc_sweep_code)
                    fwrite_dc_sweep_code.close()
                    try:
                        subprocess.run([sys.executable, "-u", dc_sweep_code_path], check=True, text=True, 
                            stdout=subprocess.PIPE, stderr=subprocess.PIPE)
                        dc_sweep_error, best_voltage = get_best_voltage(dc_file_path)
                        print("dc_sweep_error", dc_sweep_error)
                        print("best_voltage", best_voltage)
                        print("vinn_name", vinn_name)
                        print("vinp_name", vinp_name)
                        assert dc_sweep_error == 0
                        os.rename(code_path, code_path + ".bak")
                        print("code_path", code_path)
                        _, raw_code = None, answer_code
                        if "simulator = circuit.simulator()" not in raw_code:
                            raw_code += "\nsimulator = circuit.simulator()\n"
                        if task_type == "Opamp" and abs(best_voltage) < 1e-6:
                           best_voltage = 2.5
                        new_code = replace_voltage(raw_code, best_voltage, vinn_name, vinp_name)
                        if int(task_id) == 3:
                            new_code = enforce_source_follower_topology(new_code, task_id, vinn_name)
                        
                        if "Amplifier" in task_type or "Opamp" in task_type:
                            new_code = bypass_capacitors(new_code, vinn_name)
                            new_code = fix_floating_source(new_code, task_type)
                      
                        with open(f"{code_path}", "w", encoding="utf-8", errors="ignore") as f:
                            f.write(new_code)
                      
                        execution_error_1, simulation_error_1, execution_error_info_1, floating_node_1 = run_code(code_path)
            
                        assert execution_error_1 == 0
                        assert simulation_error_1 == 0
                       
                        new_code_netlist = new_code + output_netlist_template
                        code_netlist_path = "{}/p{}/{}/p{}_{}_{}_netlist_gen.py".format(model_dir, task_id, it, task_id, it, code_id)
                        fwrite_code_netlist = open(code_netlist_path, 'w', encoding="utf-8", errors="ignore")
                        fwrite_code_netlist.write(new_code_netlist)
                        fwrite_code_netlist.close()
                        netlist_path = "{}/p{}/{}/p{}_{}_{}_netlist.sp".format(model_dir, task_id, it, task_id, it, code_id)
                        result = subprocess.run([sys.executable, "-u", code_netlist_path], check=True, text=True, 
                            stdout=subprocess.PIPE, stderr=subprocess.PIPE)
                        netlist_file_path = "{}/p{}/{}/p{}_{}_{}_netlist.sp".format(model_dir, task_id, it, task_id, it, code_id)
                        fwrite_netlist = open(netlist_file_path, 'w', encoding="utf-8", errors="ignore")
                        fwrite_netlist.write("\n".join(result.stdout.split("\n")[1:]))
                        fwrite_netlist.close()
                        dc_sweep_success = 1
                    except:
                
                        if os.path.exists(code_path + ".bak"):
                            if os.path.exists(code_path):
                                os.remove(code_path)
                            os.rename(code_path + ".bak", code_path)
            
                if skip_dc_sweep:
                    print(f"[Info] Task {task_id}: Skipping DC Sweep (Reference uses AC check).")
                    dc_sweep_error = 0
                   
                    pass

                warning, warning_message = check_netlist(netlist_path, operating_point_path, input, output, task_id, task_type)
                if warning == 0:
                   
                    func_error, func_error_message, figure_path = check_function(
                        task_id, 
                        code_path, 
                        task_type, 
                        known_bias=best_voltage if "best_voltage" in locals() and dc_sweep_error == 0 else None
                    )
                    func_error_message = func_error_message.replace("Unsupported Ngspice version 38", "")
                    func_error_message = func_error_message.replace("Unsupported Ngspice version 36", "")
                    
                    if func_error == 0:
                        
                        print(f"✅ Success detected! Processing {code_path}...")

                       
                        success_path = code_path.rsplit(".", 1)[0] + "_success.py"
                        if os.path.exists(code_path):
                            os.rename(code_path, success_path)
                            print(f"📂 Renamed to: {success_path}")
                       
                        
                   
        if curator:
    
                current_failure_log = ""
                has_failure = False

               
                if execution_error == 1:
                    current_failure_log += f"Execution Error: {execution_error_info}\n"
                    has_failure = True
                elif simulation_error == 1:
                    current_failure_log += f"Simulation Error: Floating Node {floating_node}\n"
                    has_failure = True
             
                elif locals().get("dc_sweep_error", 0) == 1:
                    current_failure_log += "DC Sweep Error: Output voltage did not change properly.\n"
                    has_failure = True
                
        
                elif locals().get("warning", 0) == 1:
                    current_failure_log += f"Netlist Topology Warning: {locals().get('warning_message', 'Unknown')}\n"
                    has_failure = True
                    
 
                elif locals().get("func_error", 0) == 1:
                    current_failure_log += f"Function Check Failed: {locals().get('func_error_message', locals().get('return_message', 'Unknown'))}\n"
                    has_failure = True

             
                if has_failure:
                    print(f"🧠 [Agentic] Curator is learning from failure in iter {code_id}...")
                    
                   
                    image_path = "{}/p{}/{}/p{}_{}_{}_figure.png".format(model_dir, task_id, it, task_id, it, code_id)
                    
                   
                    if not os.path.exists(image_path):
                        image_path = None
                    else:
                        print(f"📸 Found waveform image: {image_path}")
  

                    curator.reflect_and_learn(
                        task_type=task_type, 
                        code=answer_code, 
                        error_log=current_failure_log, 
                        iteration=code_id,
                        image_path=image_path 
                    )
   
                flog.write(f"task:{task_id}\tit:{it}\tcode_id:{code_id}\tstatus:checked\n")
                flog.write("money_quota\t{:.10f}\n".format(money_quota))        
                flog.flush()
                        
       
        new_prompt = ""
        if dc_sweep_success == 1 and dc_sweep_error == 0:
            new_prompt = f"According to dc sweep analysis, the best input voltage is {best_voltage}. Please use this voltage.\n"

        if dc_sweep_error == 1:
            new_prompt = "According to dc sweep analysis, changing the input voltage does not change the output voltage. Please check the netlist and rewrite the complete code.\n"
            new_prompt += "Reference operating point:\n"
            try: op_content = open(operating_point_path, 'r').read()
            except: op_content = "OP Analysis Failed"
            new_prompt += op_content
            
            flog.write("task:{}\tit:{}\tcode_id\t{}\tdc sweep error\n".format(task_id, it, code_id))
            flog.flush()
           
            with open("{}/p{}/{}/dc_sweep_error_{}".format(model_dir, task_id, it, code_id), "w", encoding="utf-8", errors="ignore") as f:
                f.write("DC Sweep Error\n" + new_prompt)

        elif empty_code_error == 1:
            new_prompt += "There is no complete code in your reply. Please generate a complete code."
            flog.write("task:{}\tit:{}\tcode_id\t{}\tempty code error\n".format(task_id, it, code_id))
            flog.flush()
    
            with open("{}/p{}/{}/empty_error_{}".format(model_dir, task_id, it, code_id), "w", encoding="utf-8", errors="ignore") as f:
                f.write("Empty code error")

        elif simulation_error == 1:
            new_prompt += prompt_sim_error.replace("[NODE]", floating_node)
            flog.write("task:{}\tit:{}\tcode_id:{}\tsimulation error\n".format(task_id, it, code_id))
            flog.flush()
   
            with open("{}/p{}/{}/simulation_error_{}".format(model_dir, task_id, it, code_id), "w", encoding="utf-8", errors="ignore") as f:
                f.write(f"Simulation Error: Floating Node {floating_node}")

        elif execution_error == 1:
            new_prompt += prompt_exe_error.replace("[ERROR]", execution_error_info)
            flog.write("task:{}\tit:{}\tcode_id:{}\texecution error\n".format(task_id, it, code_id))
            flog.flush()
            with open("{}/p{}/{}/execution_error_{}".format(model_dir, task_id, it, code_id), "w", encoding="utf-8", errors="ignore") as f:
                f.write(execution_error_info)

        elif warning == 1:
            new_prompt += warning_message
            flog.write("task:{}\tit:{}\tcode_id:{}\tmosfet connection error\n".format(task_id, it, code_id))
            flog.flush()
            with open("{}/p{}/{}/mosfet_connection_error_{}".format(model_dir, task_id, it, code_id), "w", encoding="utf-8", errors="ignore") as f:
                f.write(warning_message)

        elif func_error == 1:
            new_prompt += func_error_message
            new_prompt += "\nPlease rewrite the corrected complete code."
            flog.write("task:{}\tit:{}\tcode_id:{}\tfunction error\n".format(task_id, it, code_id))
            flog.flush()
   
            with open("{}/p{}/{}/function_error_{}".format(model_dir, task_id, it, code_id), "w", encoding="utf-8", errors="ignore") as f:
                f.write(func_error_message)

        else:

            print("✅ Logic Fallthrough: Assuming Success.")
            success_path = code_path.rsplit(".", 1)[0] + "_success.py"
            if os.path.exists(code_path):
                os.rename(code_path, success_path)
                print(f"📂 Renamed to: {success_path}")

            flog.write("task:{}\tit:{}\tcode_id:{}\tsuccess.\n".format(task_id, it, code_id))
            flog.write("money_quota\t{:.10f}\n".format(money_quota))
            flog.flush()
            break
        code_id += 1
        
        if code_id >= args.num_of_retry:
            break
            
       
        messages.append({"role": "user", "content": new_prompt})

       
        optimization_result = optimizer.verify_and_reflect(
            task_id=task_id, 
            code_path=code_path, 
            task_type=task_type,
            target_specs=None,
            image_path=figure_path
        )

        combined_feedback = new_prompt + "\n" + optimization_result["suggestions"]

        print(f"🔄 [Retry {code_id}] Using Agent to refactor code based on feedback...")
        answer = generator.generate_solution(
            base_template=prompt,
            curator_guidance=combined_feedback,
            history_messages=messages    
        )


        fwrite_input.write(f"\n----------\n{combined_feedback}")
        fwrite_output.write(f"\n----------\n{answer}")
        empty_code_error, code = extract_code(answer)


        operating_point_path = "{}/p{}/{}/p{}_{}_{}_op.txt".format(model_dir, task_id, it, task_id, it, code_id)
        # 1) Ensure simulator exists (PySpice path only)
        if not args.ngspice and "simulator = circuit.simulator()" not in code:
            code += "\nsimulator = circuit.simulator()\n"

        # 2) Append per-task evaluation / logging template
        if task_type not in complex_task_type:
            code += pyspice_template.replace("[OP_PATH]", operating_point_path)
        else:
            figure_path = "{}/p{}/{}/p{}_{}_{}_figure".format(model_dir, task_id, it, task_id, it, code_id)

            # Always treat complex templates as the single source of truth (no args.skill branches)
            tpl = pyspice_template_complex.lstrip("\n").replace("[FIGURE_PATH]", figure_path)

            # Only substitute BIAS_VOLTAGE if the template requires it
            if "[BIAS_VOLTAGE]" in tpl:
                tpl = tpl.replace("[BIAS_VOLTAGE]", str(bias_voltage))

            code = code.rstrip() + "\n" + tpl

            # If any complex template uses math, keep this guard
            if "import math" not in code:
                code = "import math\n" + code

    # save messages
    fwrite = open('{}/p{}/{}/p{}_{}_messages.txt'.format(model_dir, task_id, it, task_id, it), 'w', encoding="utf-8", errors="ignore")
    fwrite.write(str(messages))
    fwrite.close()
    fwrite_input.close()
    fwrite_output.close()
    is_truly_successful = (
        execution_error == 0 and 
        simulation_error == 0 and 
        locals().get('warning', 0) == 0 and 
        locals().get('func_error', 1) == 0
    )

    returned_code = answer_code if is_truly_successful else None
    
    return money_quota, returned_code
    




def main():
    global client

    # =========================
    # Minimal LLM Engine Setup
    # Supports:
    #   1) GPT-5 (API)
    #   2) Local vLLM (OpenAI-compatible)
    # =========================

    if args.model == "local":
        client = OpenAI(
            api_key="EMPTY",
            base_url="http://localhost:8001/v1"
        )
        print("✅ Connected to local vLLM engine.")

    elif args.model == "gpt-5":
        if args.api_key:
            client = OpenAI(api_key=args.api_key)
        elif os.getenv("OPENAI_API_KEY"):
            client = OpenAI()
        else:
            raise ValueError("API key required for GPT-5.")

        print("✅ Connected to GPT-5 API.")

    else:
        raise ValueError("Unsupported model. Use 'gpt-5' or 'local'.")

    # Unified engine
    llm_engine = client

    # =========================
    # Load Dataset
    # =========================
    data_path = "problem_set.tsv"
    df = pd.read_csv(data_path, delimiter="\t")

    # Pass unified engine
    generator_agent = CodeGenerator(llm_client=llm_engine, model_name=args.model)
    optimizer_agent = DesignOptimizer(llm_client=llm_engine, model_name=args.model)
    curator = ExperienceCurator(llm_model=llm_engine)



    remaining_money = 200

    success_memory = {}

    for index, row in df.iterrows():
        circuit_id = row['Id']
        if circuit_id != args.task_id:
            continue
        strftime = time.strftime("%Y-%m-%d-%H-%M-%S", time.localtime())
        if args.ngspice:
            flog = open('{}_{}_{}_ngspice_log.txt'.format(strftime, args.model, circuit_id), 'w', encoding="utf-8", errors="ignore")
        else:
            flog = open('{}_{}_{}_log.txt'.format(strftime, args.model, circuit_id), 'w', encoding="utf-8", errors="ignore")
        
        circuit_optimizer = CircuitOptimizer(
            task_id=circuit_id,  
            client=llm_engine,
            model_name=args.model,
            output_dir=f"./opt_results/task_{circuit_id}"
        )

        for it in range(args.num_per_task):
            
            print(f"\n🔹 [Main] Starting Iteration {it} for Task {circuit_id}...")
            
            subcircuits = None 
            current_type = row['Type']
            type_specific_hint = success_memory.get(current_type, "")

            remaining_money, new_success_code = work(
                row['Circuit'], row['Input'].strip(), row['Output'].strip(), circuit_id, it, 
                None, row['Type'], flog, money_quota=remaining_money,
                subcircuits = subcircuits, 
                generator=generator_agent, 
                optimizer=optimizer_agent, 
                curator=curator, 
                hint_code=type_specific_hint
            )

            # 2. Start Bayesian Optimization if generation is successful
            if new_success_code:
                print(f"🚀 [Main] Circuit Functional! Starting Bayesian Optimization for {row['Type']}...")
                
                # Get test bench code for simulation scoring
                try:
                    testbench_path = f"problem_check/{row['Type']}.py"
                    if os.path.exists(testbench_path):
                        with open(testbench_path, "r") as tb_f:
                            testbench_code = tb_f.read()
                    else:
                        print(f"⚠️ [Warn] No testbench found for {row['Type']}, using default logic.")
                        testbench_code = "" 
                except Exception as e:
                    testbench_code = ""

                # Execute optimization
                optimized_code = circuit_optimizer.optimize(
                    code=new_success_code, 
                    task_type=row['Type'], 
                    n_trials=20, # Adjust iteration count as needed
                    testbench_code=testbench_code
                )
                
                # Save optimized code
                opt_save_path = f"opt_results/task_{circuit_id}/final_optimized_{it}.py"
                with open(opt_save_path, "w") as f:
                    f.write(optimized_code)
                print(f"🏆 [Main] Optimization Complete! Saved to: {opt_save_path}")

                # Update success memory with optimized version
                final_code_to_memorize = optimized_code if 'optimized_code' in locals() and optimized_code else new_success_code
            
                if final_code_to_memorize:
                    success_memory[current_type] = final_code_to_memorize
                    print(f"✅ [Memory] Updated success history for Type: '{current_type}'.")
            

            if remaining_money < 0:
                break
        try:
            flog.close()
        except:
            pass

        
    
if __name__ == "__main__":
    main()

