"""vrt.py + gate vrt: taksonomi resmi, node karangan, alias, WRONG_PARENT."""

import json

import pytest

from controlplane.verifier import gates
from controlplane.verifier import vrt as vrt_mod


@pytest.fixture(scope="module")
def taxonomy():
    with open(vrt_mod.taxonomy_path("1.19"), encoding="utf-8") as fh:
        return json.load(fh)["content"]


# --- resolusi token ------------------------------------------------------------

def test_id_tunggal_valid(taxonomy):
    out = vrt_mod.check_text("VRT node: `cross_site_scripting_xss`", taxonomy=taxonomy)
    assert out["ok"], out["unmatched"]


def test_path_penuh_ssrf_valid(taxonomy):
    out = vrt_mod.check_text(
        "VRT: `server_security_misconfiguration/server_side_request_forgery_ssrf/internal_data_exposure`",
        taxonomy=taxonomy)
    assert out["ok"], out["unmatched"]
    assert out["results"][0]["priority"] is not None


def test_alias_ssrf_resolve(taxonomy):
    out = vrt_mod.check_text("VRT: `ssrf`", taxonomy=taxonomy)
    assert out["ok"], out["unmatched"]
    assert "request forgery" in out["results"][0]["path"].lower()


def test_node_karangan_gagal(taxonomy):
    out = vrt_mod.check_text(
        "VRT: `sensitive_information_disclosure.visible_debugging_or_diagnostic_information`",
        taxonomy=taxonomy)
    assert not out["ok"]
    assert len(out["unmatched"]) == 1


def test_wrong_parent_terdeteksi(taxonomy):
    out = vrt_mod.check_text("VRT: `server_side_injection/ssrf`", taxonomy=taxonomy)
    assert out["ok"]
    assert out["results"][0]["wrong_parent"] is True


def test_baris_tanpa_vrt_diabaikan(taxonomy):
    out = vrt_mod.check_text("field `alert_name` dan `before_id` di body", taxonomy=taxonomy)
    assert out["checked"] == 0
    assert out["ok"]


def test_hostname_dan_file_ext_bukan_node(taxonomy):
    text = "VRT: `app.example.com` `report.pdf` `v1.19`"
    out = vrt_mod.check_text(text, taxonomy=taxonomy)
    assert out["checked"] == 0


# --- CLI + taksonomi cache ------------------------------------------------------

def test_taxonomy_file_repo_ada():
    assert vrt_mod.os.path.exists(vrt_mod.taxonomy_path("1.19"))


def test_main_report_karangan_exit_1(tmp_path):
    report = tmp_path / "r.md"
    report.write_text("VRT: `sensitive_information_disclosure.visible_debugging_or_diagnostic_information`\n",
                      encoding="utf-8")
    assert vrt_mod.main(["vrt-check", str(report)]) == 1


def test_main_report_bersih_exit_0(tmp_path):
    report = tmp_path / "r.md"
    report.write_text("VRT node: `xss`\n", encoding="utf-8")
    assert vrt_mod.main(["vrt-check", str(report)]) == 0


def test_main_tanpa_argumen_exit_2():
    assert vrt_mod.main(["vrt-check"]) == 2


# --- gate vrt (blocking) ---------------------------------------------------------

def test_gate_vrt_tanpa_klaim_lolos():
    verdict = gates.gate_vrt({"poc_markdown": "## Title\n\nXSS biasa tanpa VRT"}, {})
    assert verdict.passed is True
    assert verdict.reason == "no_vrt_node_claimed"


def test_gate_vrt_node_valid_lolos(taxonomy):
    poc = "## Title\n\nSSRF\n\nVRT node: `server_side_request_forgery_ssrf`"
    verdict = gates.gate_vrt({"poc_markdown": poc}, {})
    assert verdict.passed is True, verdict.detail


def test_gate_vrt_node_karangan_diblokir():
    poc = ("## Title\n\nInfo\n\nVRT: "
           "`sensitive_information_disclosure.visible_debugging_or_diagnostic_information`")
    verdict = gates.gate_vrt({"poc_markdown": poc}, {})
    assert verdict.passed is False
    assert verdict.reason == "fabricated_vrt_node"


def test_gate_vrt_dalam_run_gates_blocking():
    poc = "## Title\n\nInfo\n\nVRT: `ssrf`"
    finding = {"poc_markdown": poc, "raw_request_response": "", "target_id": "t1"}
    out = gates.run_gates(finding, {"target": {"id": "t1", "status": "active"}})
    assert "vrt" not in out["blocked_by"], out["gates"]["vrt"]


def test_gate_vrt_karangan_dalam_run_gates_diblokir():
    poc = ("## Title\n\nInfo\n\nVRT: "
           "`sensitive_information_disclosure.visible_debugging_or_diagnostic_information`")
    finding = {"poc_markdown": poc, "raw_request_response": "", "target_id": "t1"}
    out = gates.run_gates(finding, {"target": {"id": "t1", "status": "active"}})
    assert out["passed"] is False
    assert "vrt" in out["blocked_by"]
