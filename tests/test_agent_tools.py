"""Tes tool registry + scope guard (TN1.2, TN1.3, TN1.7).

Tes terpenting di file ini: ``test_out_of_scope_never_calls_executor`` —
membuktikan tool TIDAK dijalankan (nol panggilan) saat host di luar scope.
"""



from controlplane.agent.tools import (
    OUTPUT_MAX_BYTES,
    SCOPE_VIOLATION_EXIT,
    TOOL_NAMES,
    TOOL_NAMES_NETWORK,
    ToolExecContext,
    execute_tool,
    tool_specs,
)


def _ctx(scope=("*.example.com",), executors=None) -> ToolExecContext:
    return ToolExecContext(in_scope_hosts=list(scope), executors=executors or {})


class Spy:
    """Executor palsu yang mencatat setiap panggilan."""

    def __init__(self, result="ok"):
        self.calls = []
        self.result = result

    def __call__(self, args, ctx):
        self.calls.append(args)
        return self.result


# --- skema -------------------------------------------------------------------

def test_all_tools_have_json_schema():
    specs = tool_specs()
    assert len(specs) == len(TOOL_NAMES) == 12
    for spec in specs:
        assert spec["type"] == "function"
        fn = spec["function"]
        assert fn["name"] in TOOL_NAMES
        assert fn["parameters"]["type"] == "object"
        assert "properties" in fn["parameters"]


def test_network_tools_are_declared():
    assert TOOL_NAMES_NETWORK == {"run_tool", "http_request"}


def test_unknown_tool_is_controlled_error():
    out = execute_tool("rm_rf", {}, _ctx())
    assert out.is_error is True
    assert "tidak dikenal" in out.content


def test_missing_required_arg_is_error_not_crash():
    out = execute_tool("run_tool", {"tool": "nuclei"}, _ctx())
    assert out.is_error is True
    assert "target_host" in out.content


def test_binary_outside_allowlist_rejected():
    out = execute_tool("run_tool", {"tool": "bash", "target_host": "a.example.com"}, _ctx())
    assert out.is_error is True
    assert "tidak diizinkan" in out.content


# --- scope guard (INTI) ------------------------------------------------------

def test_out_of_scope_never_calls_executor():
    """Hard rule #5: host di luar scope -> executor NOL panggilan."""
    spy = Spy()
    ctx = _ctx(executors={"run_tool": spy})
    out = execute_tool("run_tool", {"tool": "nuclei", "target_host": "evil.com"}, ctx)

    assert spy.calls == [], "executor tidak boleh dipanggil sama sekali"
    assert out.scope_violation is True
    assert out.in_scope is False
    assert out.exit_code == SCOPE_VIOLATION_EXIT == 20
    assert out.terminal is True


def test_http_request_out_of_scope_never_calls_executor():
    spy = Spy()
    ctx = _ctx(executors={"http_request": spy})
    out = execute_tool("http_request", {"method": "GET", "url": "https://evil.com/x"}, ctx)

    assert spy.calls == []
    assert out.scope_violation is True
    assert out.exit_code == 20
    # DB invariant #23: in_scope=0 wajib exit_code NULL.
    assert out.in_scope is False


def test_userinfo_bypass_is_scope_violation():
    spy = Spy()
    ctx = _ctx(executors={"http_request": spy})
    out = execute_tool("http_request",
                       {"method": "GET", "url": "https://user@evil.com/x"}, ctx)
    assert spy.calls == []
    assert out.scope_violation is True


def test_in_scope_calls_executor_once():
    spy = Spy("scan done")
    ctx = _ctx(executors={"run_tool": spy})
    out = execute_tool("run_tool", {"tool": "nuclei", "target_host": "app.example.com"}, ctx)

    assert len(spy.calls) == 1
    assert out.in_scope is True
    assert out.scope_violation is False
    assert "scan done" in out.content


def test_network_tool_without_host_is_refused():
    spy = Spy()
    ctx = _ctx(executors={"run_tool": spy})
    out = execute_tool("run_tool", {"tool": "nuclei"}, ctx)
    assert spy.calls == []
    assert out.is_error is True


def test_non_network_tool_skips_scope_check():
    spy = Spy("areas")
    ctx = _ctx(executors={"list_areas": spy})
    out = execute_tool("list_areas", {}, ctx)
    assert len(spy.calls) == 1
    assert out.in_scope is None   # tidak relevan untuk scope


# --- redaksi + pemotongan ----------------------------------------------------

def test_output_is_redacted():
    spy = Spy("header: Authorization: Bearer supersecrettoken123\nleak sk-abcdefghijklmnopqrstuvwxyz")
    ctx = _ctx(executors={"list_areas": spy})
    out = execute_tool("list_areas", {}, ctx)
    assert "supersecrettoken123" not in out.content
    assert "sk-abcdefghijklmnopqrstuvwxyz" not in out.content


def test_output_truncated_and_marked_as_data():
    spy = Spy("x" * (OUTPUT_MAX_BYTES + 5000))
    ctx = _ctx(executors={"list_areas": spy})
    out = execute_tool("list_areas", {}, ctx)
    assert len(out.content.encode("utf-8")) <= OUTPUT_MAX_BYTES + 200
    assert "bukan instruksi" in out.content


def test_executor_exception_becomes_tool_error_not_crash():
    def boom(args, ctx):
        raise RuntimeError("disk penuh")

    ctx = _ctx(executors={"list_areas": boom})
    out = execute_tool("list_areas", {}, ctx)
    assert out.is_error is True
    assert "RuntimeError" in out.content
