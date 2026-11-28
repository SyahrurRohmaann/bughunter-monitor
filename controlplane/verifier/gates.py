"""Gate deterministik untuk finding (TN3.4, D-17).

Enam pemeriksaan yang **tidak** memakai file marker dan **tidak** memakai LLM.
Setiap gate mengembalikan :class:`GateVerdict` dengan bentuk stabil supaya bisa
diuji dan dirender di UI.

| Gate | Pertanyaan |
| --- | --- |
| ``quarantine`` | Apakah target/finding sedang dikarantina (jangan diteruskan)? |
| ``novelty`` | Apakah temuan ini duplikat dari finding valid yang sudah ada? |
| ``ledger`` | Apakah temuan ini sudah pernah disubmit (cegah submit ganda)? |
| ``credential`` | Apakah payload memuat rahasia yang belum jadi ``secret_ref``? |
| ``template`` | Apakah PoC memakai template/skelet standar (bukan bukti nyata)? |
| ``vrt`` | Apakah node VRT yang diklaim ada di taksonomi resmi Bugcrowd? |
| ``evidence_locus`` | Apakah bukti menunjuk lokasi konkret (URL/parameter/baris)? |

Aturan: gate **gagal = tidak lolos**, dan pemanggil wajib membiarkan status
finding di ``verifying`` (bukan ``valid``). Gate tidak pernah menulis status.
"""

from __future__ import annotations

import json
import re
from dataclasses import dataclass, field

__all__ = [
    "GateVerdict",
    "run_gates",
    "gate_quarantine",
    "gate_novelty",
    "gate_ledger",
    "gate_credential",
    "gate_template",
    "gate_vrt",
    "gate_evidence_locus",
    "GATE_NAMES",
]

GATE_NAMES: tuple[str, ...] = (
    "quarantine", "novelty", "ledger", "credential", "template", "vrt", "evidence_locus",
)

#: Gate yang bila gagal berarti temuan TIDAK boleh lanjut ke `valid`.
BLOCKING_GATES = frozenset(GATE_NAMES)


@dataclass(frozen=True)
class GateVerdict:
    """Hasil satu gate. ``passed=False`` berarti temuan tertahan."""

    gate: str
    passed: bool
    reason: str
    detail: dict = field(default_factory=dict)

    def as_dict(self) -> dict:
        return {"gate": self.gate, "passed": self.passed,
                "reason": self.reason, "detail": self.detail}


# --- 1. quarantine -----------------------------------------------------------

def gate_quarantine(finding: dict, context: dict) -> GateVerdict:
    """Tolak bila target dikarantina atau finding ditandai quarantine."""
    target = context.get("target") or {}
    if target.get("status") == "quarantined":
        return GateVerdict("quarantine", False, "target_quarantined",
                           {"target_id": target.get("id")})
    if finding.get("status") == "invalid":
        return GateVerdict("quarantine", False, "finding_invalid", {})
    return GateVerdict("quarantine", True, "ok")


# --- 2. novelty --------------------------------------------------------------

def gate_novelty(finding: dict, context: dict) -> GateVerdict:
    """Tolak temuan yang identik dengan finding `valid` yang sudah ada.

    Kunci duplikat: (target_id, bug_class, normalized_title). Sengaja
    konservatif — lebih baik menahan daripada mengirim duplikat.
    """
    others = context.get("existing_findings") or []
    my_key = _novelty_key(finding)
    for other in others:
        if other.get("id") == finding.get("id"):
            continue
        if other.get("status") in ("valid", "submitted") and _novelty_key(other) == my_key:
            return GateVerdict("novelty", False, "duplicate_of_existing",
                               {"duplicate_of": other.get("id")})
    return GateVerdict("novelty", True, "ok")


def _novelty_key(row: dict) -> tuple:
    title = re.sub(r"[^a-z0-9]+", " ", str(row.get("title") or "").lower()).strip()
    return (row.get("target_id"), row.get("bug_class"), title)


# --- 3. ledger ---------------------------------------------------------------

def gate_ledger(finding: dict, context: dict) -> GateVerdict:
    """Tolak bila finding ini sudah pernah masuk ledger submission."""
    ledger = context.get("submission_ledger") or []
    for entry in ledger:
        if entry.get("finding_id") == finding.get("id"):
            return GateVerdict("ledger", False, "already_submitted",
                               {"submission_id": entry.get("id")})
    return GateVerdict("ledger", True, "ok")


# --- 4. credential -----------------------------------------------------------

#: Pola yang menandakan NILAI rahasia konkret (bukan sekadar nama header).
#: Header ``Cookie:``/``Authorization:`` memang HARUS ada di PoC yang baik —
#: memblokirnya membuat semua temuan tertahan (false positive nyata yang
#: ditemukan saat tes N3). Yang dicari adalah nilai yang berbentuk kredensial.
_SECRET_VALUE_PATTERNS = (
    re.compile(r"eyJ[A-Za-z0-9_-]{10,}\.[A-Za-z0-9_-]{10,}\.[A-Za-z0-9_-]{10,}"),  # JWT
    re.compile(r"\bAKIA[0-9A-Z]{16}\b"),                                           # AWS
    re.compile(r"\bghp_[A-Za-z0-9]{36}\b"),                                        # GitHub
    re.compile(r"\bsk-[A-Za-z0-9]{20,}\b"),                                        # API key
    re.compile(r"-----BEGIN [A-Z ]*PRIVATE KEY-----"),                             # private key
    # Cookie sesi bernilai panjang & acak (bukan contoh pendek).
    re.compile(r"(?i)\bcookie\s*:\s*[^\n]*=[A-Za-z0-9._\-]{32,}"),
    re.compile(r"(?i)\bauthorization\s*:\s*(?:bearer|basic)\s+[A-Za-z0-9._\-]{20,}"),
)


def gate_credential(finding: dict, context: dict) -> GateVerdict:
    """Tolak bila payload memuat NILAI rahasia mentah yang belum jadi ``secret_ref``.

    Header ``Cookie``/``Authorization`` sendiri tidak diblokir: PoC yang baik
    justru menampilkannya. Yang diblokir adalah nilai yang jelas-jelas
    kredensial hidup (JWT, AWS key, GitHub token, API key, private key, atau
    cookie sesi panjang).
    """
    blob = json.dumps(finding, ensure_ascii=False, default=str)
    for pattern in _SECRET_VALUE_PATTERNS:
        if pattern.search(blob):
            # Jangan bocorkan nilainya: hanya bentuk pola.
            return GateVerdict("credential", False, "raw_secret_present",
                               {"pattern": pattern.pattern[:40]})
    return GateVerdict("credential", True, "ok")


# --- 5. template -------------------------------------------------------------

#: Frasa yang menandakan PoC masih kerangka, bukan hasil pengujian.
_PLACEHOLDER_MARKERS = (
    "lorem ipsum", "tbd", "todo", "placeholder", "xxx", "<insert",
    "contoh saja", "sample only", "ganti ini", "replace this",
)

#: Seksi wajib template submission (G10 / prevalid_gate.py TEMPLATE_REQUIRED,
#: versi pipeline joni — dipadankan dengan docs/submission-template.md).
#: Pola dicek pada awal baris heading markdown (#{1,3}) atau label mandiri.
_TEMPLATE_REQUIRED_SECTIONS: tuple[tuple[str, str], ...] = (
    ("title", r"^#{1,3}\s*Title\b|^\s*Title\s*$"),
    ("summary", r"^#{1,3}\s*Summary\b|^\s*Summary\s*$"),
    ("component", r"^#{1,3}\s*Vulnerable Component\b|^\s*Vulnerable Component\s*$"),
    ("steps", r"^#{1,3}\s*(Steps to Reproduce|Reproduction)\b|^\s*(Steps to Reproduce|Reproduction)\s*$"),
    ("impact", r"^#{1,3}\s*Impact\b|^\s*Impact\s*$"),
    ("remediation", r"^#{1,3}\s*Remediation\b|^\s*Remediation\s*$"),
)

#: Seksi advisory — hilang = WARN, tidak memblokir.
_TEMPLATE_ADVISORY_SECTIONS: tuple[tuple[str, str], ...] = (
    ("root_cause", r"^#{1,3}\s*Technical Root Cause\b|^\s*Technical Root Cause\s*$"),
    ("what_is_disclosed", r"^#{1,3}\s*What is Disclosed\b|^\s*What is Disclosed\s*$"),
)

#: Impact path wajib berlabel EVIDENCE: per langkah (Appendix C1) — bukti nyata,
#: bukan klaim teoretis. NOT DEMONSTRATED: = draf, tidak boleh submit.
_EVIDENCE_LABEL_RE = re.compile(r"EVIDENCE:")
_NOT_DEMONSTRATED_RE = re.compile(r"NOT DEMONSTRATED:")
_STEP_RE = re.compile(r"^\s*\d+\.\s", re.MULTILINE)

#: Attacker Profile blok (WAJIB di seksi Impact, template BAGIAN 2).
_ATTACKER_PROFILE_RE = re.compile(r"(?i)attacker\s+profile")
_POSITION_RE = re.compile(r"(?i)\bposition\s*:")
_NOT_ASSUMED_RE = re.compile(r"(?i)\bnot\s+assumed\s*:")


def _extract_impact_section(poc: str) -> str:
    """Isi seksi Impact saja (sampai heading `##`/`#` berikutnya di luar code fence)."""
    in_fence = False
    lines: list[str] = []
    inside = False
    for line in poc.splitlines():
        stripped = line.strip()
        if stripped.startswith("```"):
            in_fence = not in_fence
            if inside:
                lines.append(line)
            continue
        if in_fence:
            if inside:
                lines.append(line)
            continue
        if re.match(r"^#{1,3}\s+Impact\b", line):
            inside = True
            continue
        if inside and re.match(r"^#{1,2}\s+\S", line):
            break
        if inside:
            lines.append(line)
    return "\n".join(lines)


def gate_template(finding: dict, context: dict) -> GateVerdict:
    """Tegakkan template submission: seksi wajib + EVIDENCE + Attacker Profile.

    Blocking (G10): title/summary/component/steps/impact/remediation hilang,
    langkah Impact tanpa label ``EVIDENCE:``, atau Attacker Profile tidak
    lengkap (position + not assumed). Advisory (warn saja): Technical Root
    Cause, What is Disclosed.
    """
    poc = str(finding.get("poc_markdown") or "")
    low = poc.lower()
    for marker in _PLACEHOLDER_MARKERS:
        if marker in low:
            return GateVerdict("template", False, "placeholder_detected",
                               {"marker": marker})
    if len(poc.strip()) < 80:
        return GateVerdict("template", False, "poc_too_short", {"length": len(poc.strip())})

    missing = [name for name, pattern in _TEMPLATE_REQUIRED_SECTIONS
               if not re.search(pattern, poc, re.MULTILINE)]
    if missing:
        return GateVerdict("template", False, "missing_section", {"missing": missing})

    advisory_missing = [name for name, pattern in _TEMPLATE_ADVISORY_SECTIONS
                        if not re.search(pattern, poc, re.MULTILINE)]

    impact = _extract_impact_section(poc)
    if impact.strip():
        steps = len(_STEP_RE.findall(impact))
        if steps:
            evidence = len(_EVIDENCE_LABEL_RE.findall(impact))
            not_demonstrated = len(_NOT_DEMONSTRATED_RE.findall(impact))
            if not_demonstrated:
                return GateVerdict("template", False, "not_demonstrated_in_impact",
                                   {"count": not_demonstrated, "advisory_missing": advisory_missing})
            if evidence < steps:
                return GateVerdict("template", False, "impact_steps_missing_evidence",
                                   {"steps": steps, "evidence": evidence,
                                    "advisory_missing": advisory_missing})

    if not _ATTACKER_PROFILE_RE.search(impact):
        return GateVerdict("template", False, "attacker_profile_missing",
                           {"advisory_missing": advisory_missing})
    profile_blob = impact
    for field_name, pattern in (("position", _POSITION_RE), ("not_assumed", _NOT_ASSUMED_RE)):
        if not pattern.search(profile_blob):
            return GateVerdict("template", False, "attacker_profile_incomplete",
                               {"field": field_name, "advisory_missing": advisory_missing})

    return GateVerdict("template", True, "ok",
                       {"advisory_missing": advisory_missing} if advisory_missing else {})


# --- 6. vrt -------------------------------------------------------------------

def gate_vrt(finding: dict, context: dict) -> GateVerdict:
    """Node VRT di PoC wajib ada di taksonomi resmi Bugcrowd.

    Node karangan = klaim routing palsu (Appendix D template). Kandidat hanya
    diambil dari baris yang menyebut VRT. Taksonomi tidak tersedia → gagal
    (bukan lolos diam-diam).
    """
    from controlplane.verifier import vrt as vrt_mod

    poc = str(finding.get("poc_markdown") or "")
    raw = str(finding.get("raw_request_response") or "")
    text = poc if "vrt" in poc.lower() else (poc + "\n" + raw)
    candidates = vrt_mod.extract_candidates(text)
    if not candidates:
        return GateVerdict("vrt", True, "no_vrt_node_claimed")
    try:
        result = vrt_mod.check_text(text)
    except vrt_mod.VrtUnavailable as exc:
        return GateVerdict("vrt", False, "taxonomy_unavailable", {"detail": str(exc)[:120]})
    if result["unmatched"]:
        return GateVerdict(
            "vrt", False, "fabricated_vrt_node",
            {"unmatched": [r["token"] for r in result["unmatched"]][:5]})
    wrong = [r["token"] for r in result["results"] if r["wrong_parent"]]
    return GateVerdict("vrt", True,
                       "wrong_parent_warning" if wrong else "ok",
                       {"wrong_parent": wrong} if wrong else {})


# --- 7. evidence locus -------------------------------------------------------

_URL_RE = re.compile(r"https?://[^\s`)\]]+")
_PARAM_RE = re.compile(r"(?i)\b(?:parameter|param|field|header|body|cookie)\s*[:=]?\s*`?([A-Za-z0-9_.\-\[\]]{2,})`?")
_LINE_RE = re.compile(r"(?i)\b(?:line|baris)\s*[:#]?\s*\d+")
_STATUS_RE = re.compile(r"\b(?:HTTP[/ ]?\d?(?:\.\d)?\s*)?([1-5]\d{2})\b")


def gate_evidence_locus(finding: dict, context: dict) -> GateVerdict:
    """Tolak bukti yang tidak menunjuk lokasi konkret.

    Minimal satu dari: URL, nama parameter/header, nomor baris, atau status
    HTTP eksplisit di PoC/raw request. Tanpa locus, temuan tidak bisa direproduksi.
    """
    blob = " ".join([
        str(finding.get("poc_markdown") or ""),
        str(finding.get("raw_request_response") or ""),
    ])
    loci = []
    if _URL_RE.search(blob):
        loci.append("url")
    if _PARAM_RE.search(blob):
        loci.append("parameter")
    if _LINE_RE.search(blob):
        loci.append("line")
    if _STATUS_RE.search(blob):
        loci.append("http_status")
    if not loci:
        return GateVerdict("evidence_locus", False, "no_locus", {})
    return GateVerdict("evidence_locus", True, "ok", {"loci": loci})


# --- agregat ---------------------------------------------------------------

_GATES = {
    "quarantine": gate_quarantine,
    "novelty": gate_novelty,
    "ledger": gate_ledger,
    "credential": gate_credential,
    "template": gate_template,
    "vrt": gate_vrt,
    "evidence_locus": gate_evidence_locus,
}


def run_gates(finding: dict, context: dict) -> dict:
    """Jalankan tujuh gate. Return ``{passed, gates, blocked_by}``.

    ``passed`` True hanya bila SEMUA gate lolos. Gate yang gagal tidak
    mengubah status finding — pemanggil yang memutuskan (dan wajib membiarkan
    ``verifying``).
    """
    verdicts = {name: fn(finding, context) for name, fn in _GATES.items()}
    blocked = [v for v in verdicts.values() if not v.passed]
    return {
        "passed": not blocked,
        "gates": {name: v.as_dict() for name, v in verdicts.items()},
        "blocked_by": [v.gate for v in blocked],
    }
