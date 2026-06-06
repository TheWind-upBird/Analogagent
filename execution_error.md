[ERROR_STAGE] EXECUTION
[ERROR_TYPE] PYTHON_RUNTIME_OR_PYSPICE_API
[TASK_ID] 30
[MODEL] gemini-2.5-flash

[SYMPTOM]
<PASTE_TRACEBACK_HERE>

[ROOT_CAUSE_HINT]
- This is an execution-level error (Python/PySpice API/Import), not an ngspice simulation failure.
- Do NOT change circuit topology for this class of error.
- Fix only: wrong argument names, wrong units, missing imports, invalid PySpice element constructors.

[FIX_POLICY]
- If the traceback contains: "unexpected keyword argument": replace with correct PySpice keyword names.
- If it contains UnitError: use raw seconds (float) instead of @u_ns/@u_us for time args.
- If it contains AttributeError for primitive (e.g., circuit.E): do not call missing primitives; use supported PySpice classes only.
