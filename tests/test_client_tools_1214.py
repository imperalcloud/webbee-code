"""Every turn names the local tools this client runs (coding_context["client_tools"], owner 2026-12-14)."""
from imperal_sdk.tool_contract import shell_tools

from webbee.coding_context import build_coding_context


def test_the_context_names_what_the_terminal_runs(tmp_path):
    got = build_coding_context(str(tmp_path))["client_tools"]
    assert got == sorted(got) and {"read_file", "edit_file", "bash", "outline", "read_symbol"} <= set(got)
    kernel = {t.name for t in shell_tools("webbee") if t.executed_by == "kernel"}
    assert kernel and not (kernel & set(got))          # what the kernel answers is never named as the client's
