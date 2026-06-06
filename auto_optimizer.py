import optuna
import re
import json
import os
import sys
import subprocess
import time
import textwrap

class CircuitOptimizer:
    def __init__(self, task_id=None, client=None, model_name="gpt-5", output_dir="./opt_results"):
        self.task_id = task_id
        self.client = client
        self.model_name = model_name
        self.output_dir = output_dir

        if not os.path.exists(output_dir):
            os.makedirs(output_dir)

    def optimize(self, code, task_type, n_trials=20, testbench_code=None):
        print(f"[AutoOptimizer] Starting optimization for {task_type}...")
        
        code = self._clean_indentation_errors(code)
        
        search_space, template_code = self._extract_and_parameterize(code)
        
        if not search_space:
            return code

        def objective(trial):
            params = {name: trial.suggest_float(name, c['min'], c['max'], log=c.get('log', False)) 
                     for name, c in search_space.items()}

            header = f"import numpy as np\nfrom PySpice.Unit import *\nparams = {json.dumps(params)}\n"
            full_code = header + template_code
            
            if testbench_code:
                full_code += "\n\n" + testbench_code
            
            temp_file = os.path.join(self.output_dir, f"trial_{trial.number}.py")
            with open(temp_file, 'w', encoding='utf-8') as f:
                f.write(full_code)

            return self._run_simulation(temp_file, task_type)

        study = optuna.create_study(direction="maximize")
        study.optimize(objective, n_trials=n_trials)

        print(f"[AutoOptimizer] Best Performance: {study.best_value}")
        
        best_code = f"# Optimized\nparams = {json.dumps(study.best_params, indent=4)}\n" + template_code
        return best_code

    def _clean_indentation_errors(self, code):
        lines = code.split('\n')
        cleaned = []
        for line in lines:
            if line.strip().startswith("circuit.R") and not line.startswith("    "):
                cleaned.append("    " + line.strip())
            else:
                cleaned.append(line)
        return '\n'.join(cleaned)

    def _extract_and_parameterize(self, code):
        search_space = {}
        val_pattern = r"([-+]?(?:[0-9]*[.])?[0-9]+(?:[eE][-+]?[0-9]+)?(?:@u_\w+)?)"
        
        parameterized_code = code
        count = 0
        
        for pat in [r"(w\s*=\s*)" + val_pattern, r"(l\s*=\s*)" + val_pattern, r"(circuit\.R\(.*?,.*?,.*?,)\s*" + val_pattern]:
            matches = list(re.finditer(pat, parameterized_code, re.IGNORECASE))
            for match in reversed(matches):
                prefix = match.group(1)
                raw_val = match.group(2)
                
                val_clean = raw_val.lower().replace("@u_kohm", "e3").replace("@u_um", "e-6").replace("@u_u", "e-6")
                try:
                    initial_val = float(eval(val_clean.replace("@u_","")))
                except: continue

                p_key = f"param_{count}"
                search_space[p_key] = {
                    "min": initial_val * 0.2,
                    "max": initial_val * 5.0,
                    "initial": initial_val,
                    "log": True if initial_val > 0 else False
                }
                
                start, end = match.span(2)
                parameterized_code = parameterized_code[:start] + f"params['{p_key}']" + parameterized_code[end:]
                count += 1
        
        return search_space, parameterized_code

    def _run_simulation(self, code_path, task_type):
        try:
            result = subprocess.run(
                [sys.executable, "-u", code_path],
                capture_output=True, text=True, timeout=20
            )
            if result.returncode != 0: return -1e9
            
            output = result.stdout
            metrics = re.findall(r"([-+]?\d*\.?\d+)\s*(?:dB|V/V|gain)", output, re.IGNORECASE)
            if metrics:
                return max([float(m) for m in metrics])
            
            return -1e8
        except:
            return -1e9