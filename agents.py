import time
import os
from typing import List, Dict, Optional
from visual_debugger import VisualDebugger


class CodeGenerator:
    """
    [Code Generator]
    Maintains conversation history and calls the LLM to generate circuit code.
    """
    def __init__(self, llm_client, model_name):
        self.llm = llm_client
        self.model_name = model_name  # 保存模型名称
        self.visual_debugger = VisualDebugger(llm_client=self.llm, model_name=model_name)

    def generate_solution(self, 
                          base_template: str, 
                          task_description: str = "", 
                          curator_guidance: str = "",  
                          history_messages: Optional[List[Dict]] = None) -> str:
        
        messages = history_messages if history_messages is not None else []
        
        if not messages:
            messages.append({"role": "system", "content": base_template})
            user_content = f"Task Description:\n{task_description}"
            if task_description:
                messages.append({"role": "user", "content": user_content})

        if curator_guidance:
            messages.append({"role": "user", "content": f"Feedback for correction:\n{curator_guidance}"})
        
        is_fixing = len(messages) > 2
        print(f"[Generator] Generating code... Mode: {'FIX' if is_fixing else 'CREATE'}")
        
        try:
            # 修改：使用 OpenAI 标准的 chat.completions.create 接口
            resp = self.llm.chat.completions.create(
                model=self.model_name,
                messages=messages,
                temperature=1.0
            )
            # 修改：OpenAI 返回的内容在 .choices[0].message.content
            content = resp.choices[0].message.content.strip()
        except Exception as e:
            print(f"[Generator] LLM Error: {e}")
            return ""

        return content

class DesignOptimizer:
    """
    [Design Optimizer]
    Reflects on both simulation logs and waveform images to provide 
    topology fixes or parameter optimization suggestions.
    """
    def __init__(self, llm_client, model_name):
        self.llm = llm_client
        self.model_name = model_name
        self.visual_debugger = VisualDebugger(llm_client=self.llm, model_name=model_name)

    def simulator(self, code_path):
        """
        注意：此处需要确保能访问到 main_run.py 中的 run_code 函数。
        如果 run_code 在 main_run.py 中，通常需要通过 import 或将其移至 utils。
        暂时保持原样。
        """
        # 这里是一个占位符，实际运行时可能需要引用 main_run.run_code
        from main_run import run_code
        return run_code(code_path)

    def verify_and_reflect(self, task_id: int, code_path: str, task_type: str, 
                           target_specs: Dict = None, image_path: str = None) -> Dict:
        """
        Modified to support multimodal analysis of waveform images.
        """
        print(f"[Optimizer] Verifying design for Task {task_id}...")
        
        # Physical Simulation
        exec_err, sim_err, err_info, _ = self.simulator(code_path)
        is_passed = (exec_err == 0 and sim_err == 0)
        
        result = {
            "is_passed": is_passed,
            "error_info": err_info if not is_passed else "",
            "suggestions": ""
        }

        # 1. 视觉分析逻辑修复
        if image_path and os.path.exists(image_path):
            print(f"[Optimizer] Waveform image detected. Performing visual analysis...")
            # 假设 visual_debugger 已经包含了 construct_debug_message 方法
            debug_msg = self.visual_debugger.construct_debug_message(
                image_path, 
                err_info or "Simulation passed but functional metrics might be off.", 
                f"Task {task_id}: {task_type}"
            )
            
            if debug_msg.get("has_image"):
                try:
                    # 修改：OpenAI 多模态消息构建
                    messages = [{
                        "role": "user",
                        "content": [
                            {"type": "text", "text": debug_msg["content_text"]},
                            {
                                "type": "image_url", 
                                "image_url": {"url": f"data:image/png;base64,{debug_msg['content_image']}"}
                            }
                        ]
                    }]
                    
                    reflection = self.llm.chat.completions.create(
                        model=self.model_name,
                        messages=messages,
                        temperature=0.1
                    )
                    result["suggestions"] = reflection.choices[0].message.content
                    print(f"[Optimizer] Visual analysis complete.")
                except Exception as e:
                    print(f"[Optimizer] Multimodal LLM Error: {e}")

        # 2. 文本反馈逻辑修复
        if is_passed and target_specs and not result["suggestions"]:
            analysis_prompt = (
                f"As an analog expert, analyze this simulation log and suggest improvements.\n"
                f"Task: {task_type}\n"
                f"Target Specs: {target_specs}\n"
                f"Execution Log: {err_info}\n"
                f"Provide sizing or topology adjustments."
            )
            try:
                reflection = self.llm.chat.completions.create(
                    model=self.model_name,
                    messages=[{"role": "user", "content": analysis_prompt}],
                    temperature=0.1
                )
                result["suggestions"] = reflection.choices[0].message.content
            except Exception as e:
                print(f"[Optimizer] Textual Reflection Error: {e}")
                result["suggestions"] = "Optimize device sizing for better performance margin."

        return result