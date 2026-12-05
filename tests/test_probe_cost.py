"""The kernel's own calls (tool_request by="kernel") are its measurement, never her priced step (owner 2026-10-25;
live 2026-12-05: its probes read as her "Shell Exec" repeats). Told apart by the field, not by a list of markers."""
from tests.test_guide_and_semantic_ux import _make_sink


def test_kernel_calls_fold_into_one_quiet_line_before_her_next_step():
    sink, buf = _make_sink(width=90, color_mode="none", lang="ru")
    sink.begin_turn()
    for _ in range(3):
        sink.kernel_checked("bash")
    assert "ядро проверило" not in buf.getvalue()                       # nothing until her next step
    sink.tool_start("read_file", {"path": "a.py"})
    raw = buf.getvalue()
    assert raw.count("ядро проверило: 3") == 1
    assert sink._step_index == 0 and sink._tools == 1                    # no step, no price for the kernel's calls


def test_kernel_calls_at_the_end_are_said_before_the_answer():
    sink, buf = _make_sink(width=90, color_mode="none", lang="en")
    sink.begin_turn()
    sink.kernel_checked("bash")
    sink.end_turn("done")
    assert "the kernel checked 1" in buf.getvalue()
