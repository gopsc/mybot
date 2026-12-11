"""Versioned operation order shared by LLVM and ctypes (see c_runtime/mybot_rt.h)."""
from __future__ import annotations

ABI_VERSION = 1
OPERATIONS = (
    "budget_check", "run_enter", "depth_enter", "depth_leave",
    "scope_push", "scope_pop", "session_push", "session_pop", "declare", "reflex_bind",
    "header_begin", "resolve_header", "param_begin_row", "param_set_f64", "param_set_value",
    "param_inherit", "capture_freeze", "mark_echo", "dispatch_device", "capture_apply",
    "reflex_return", "fork_push", "fork_absorb", "fork_close", "unwind", "set_error",
    "expr_begin", "expr_end", "eval_step", "push_f64", "push_bool", "push_text", "var_read",
    "select_field", "select_index", "number_pair", "binary_value", "negate_value",
    "logical_value", "drop_value", "condition", "numeric_row", "resolve_device", "capture_key", "slot_probe",
    "numeric_table", "static_header", "row_dispatch",
)
