"""VRT node validator (Appendix D template submission).

VRT node id adalah identifier mesin, bukan prosa. Token yang tampak masuk
akal (``sensitive_information_disclosure.visible_debugging_or_diagnostic_information``)
bisa dirakit dari kosakata temuan sendiri dan tetap tidak ada di taksonomi
resmi mana pun. Field Weakness menentukan routing report di Bugcrowd — node
karangan terbantahkan begitu triager membuka taksonomi, dan bantahan itu
merusak kredibilitas semua klaim lain di laporan.

Dua pintu masuk:

- :func:`check_text` — dipakai gate ``vrt`` di :mod:`controlplane.verifier.gates`.
- :func:`main` — CLI ``python -m controlplane.cli vrt-check <report.md>``
  (exit 0/1/2, setara scripts joni).

Aturan resolusi sama dengan vrt_check.py profil joni: id langsung, path id,
path nama/alias; tanpa drop-segment (mencegah id karangan dicuci lewat prefix).
"""

from __future__ import annotations

import json
import os
import re
import sys
import urllib.request

__all__ = [
    "VrtUnavailable",
    "load_taxonomy",
    "index_nodes",
    "check_text",
    "main",
]

HERE = os.path.dirname(os.path.abspath(__file__))
DEFAULT_VERSION = "1.19"
TAXONOMY_URL = ("https://bugcrowd.com/vulnerability-rating-taxonomy/%s.json")

#: Token tunggal sah (`` `ssrf` `` → alias) + path multi-segmen. `+` lama hanya
#: menerima multi-segmen, alias backtick tunggal lolos tak terdeteksi.
ID_RE = re.compile(r"`([a-z][a-z0-9_]*(?:[./][a-z0-9_]+)*)`")

NOT_VRT_RE = re.compile(
    r"^(https?|www|GET|POST|PUT|DELETE|PATCH|HEAD|OPTIONS|HTTP|Bearer|X-|"
    r"application|text|image|audio|video|json|html|xml|utf|md|py|sh|js|mjs|"
    r"png|jpg|jpeg|gif|svg|pdf|txt|csv|yaml|yml|toml|env|log|db|sqlite|"
    r"curl|grep|awk|sed|python3?|node|npm|pip|bash|true|false|none|null|"
    r"p[1-5]|cvss|vrt|sha256|e\.g|i\.e|etc|vs)",
    re.IGNORECASE,
)

HOSTNAME_RE = re.compile(
    r"\.(com|net|org|io|dev|app|xyz|cloud|ai|co|me|id|eu|uk|us)$", re.IGNORECASE)

FILE_EXT_RE = re.compile(r"\.(txt|html|png|jpg|pdf|json|md|py|sh|js|log|csv)$")
VERSION_RE = re.compile(r"^v\d+(\.\d+)*$")

ALIASES = {
    "ssrf": "server_side_request_forgery",
    "idor": "insecure_direct_object_references",
    "pii": "pii_leakage",
    "sqli": "sql_injection",
    "xss": "cross_site_scripting",
    "rce": "remote_code_execution",
    "lfi": "file_inclusion",
    "xxe": "external_entity",
    "ssti": "template_injection",
    "csrf": "cross_site_request_forgery",
    "bac": "broken_access_control",
    "broken_access_control": "broken_access_control",
}


class VrtUnavailable(Exception):
    """Taksonomi tidak bisa dimuat (cache hilang + unduh gagal)."""


def taxonomy_path(version: str) -> str:
    return os.path.join(HERE, "vrt_%s.json" % version)


def load_taxonomy(version: str = DEFAULT_VERSION) -> list:
    """Muat taksonomi dari cache; unduh sekali bila cache absen."""
    path = taxonomy_path(version)
    if not os.path.exists(path):
        url = TAXONOMY_URL % version
        sys.stderr.write("downloading %s\n" % url)
        try:
            with urllib.request.urlopen(url, timeout=30) as resp, open(path, "wb") as fh:
                fh.write(resp.read())
        except Exception as exc:
            raise VrtUnavailable("cannot load taxonomy %s: %s" % (version, exc)) from exc
    try:
        with open(path, encoding="utf-8") as fh:
            return json.load(fh)["content"]
    except (OSError, KeyError, json.JSONDecodeError) as exc:
        raise VrtUnavailable("taxonomy %s tidak sah: %s" % (path, exc)) from exc


def _slug(name: str) -> str:
    return re.sub(r"[^a-z0-9]+", "_", (name or "").lower()).strip("_")


def index_nodes(nodes: list, out: dict | None = None, path: tuple = (),
                by_name: dict | None = None) -> tuple[dict, dict]:
    """({id: [occurrence, ...]}, {name_slug: [id]}).

    Satu id boleh muncul di beberapa kategori (``sensitive_data_exposure`` ada
    di ``Active Directory (AD)`` dan ``Sensitive Data Exposure``) — simpan semua
    occurrence supaya ancestor path yang sah tidak dianggap rusak karena
    occurrence pertamanya salah.
    """
    if out is None:
        out, by_name = {}, {}
    for node in nodes:
        nid = node.get("id")
        name = node.get("name")
        if nid:
            out.setdefault(nid, []).append((
                name, node.get("type"), node.get("priority"),
                " > ".join(path + (name or nid,)),
            ))
        if name:
            by_name.setdefault(_slug(name), []).append(nid)
        index_nodes(node.get("children") or [], out, path + (name or nid,), by_name)
    return out, by_name


def _occurrence_combos(index: dict, segments: list):
    pools = [index[s] for s in segments]
    if not pools:
        return

    def rec(i, acc):
        if i == len(pools):
            yield tuple(acc)
            return
        for meta in pools[i]:
            acc.append(meta)
            yield from rec(i + 1, acc)
            acc.pop()

    yield from rec(0, [])


def _resolve_segment(seg: str, by_name: dict, index: dict) -> str | None:
    if seg in index:
        return seg
    if seg in by_name:
        return by_name[seg][0]
    needle = ALIASES.get(seg)
    if needle:
        for nid in index:
            if needle in nid:
                return nid
        for name_slug, ids in by_name.items():
            if needle in name_slug:
                return ids[0]
    return None


def extract_candidates(text: str) -> list[tuple[int, str]]:
    """Token backtick mirip VRT id, hanya di baris yang menyebut VRT.

    Token snake_case backtick di luar baris VRT jauh lebih sering nama field
    JSON (``alert_name``) — scan penuh menenggelamkan cek asli dalam noise.
    """
    found = []
    for lineno, line in enumerate(text.splitlines(), 1):
        if "vrt" not in line.lower():
            continue
        for m in ID_RE.finditer(line):
            tok = m.group(1)
            if NOT_VRT_RE.match(tok):
                continue
            if HOSTNAME_RE.search(tok):
                continue
            if FILE_EXT_RE.search(tok):
                continue
            if VERSION_RE.match(tok):
                continue
            if tok.lower() in ("n/a", "na", "none", "null"):
                continue
            found.append((lineno, tok))
    return found


def check_token(tok: str, index: dict, by_name: dict) -> tuple[str, tuple, str | None] | None:
    """(id, meta, flag) atau None. flag None atau 'WRONG_PARENT'.

    Tiga bentuk diterima: id tunggal, path id, path nama/alias. Drop-segment
    sengaja TIDAK didukung — itu cara id karangan dicuci jadi id nyata lewat
    prefix.
    """
    segments = [s for s in re.split(r"[./]", tok) if s]
    if not segments:
        return None

    if len(segments) == 1 and segments[0] in index:
        return (segments[0], index[segments[0]][0], None)

    if all(s in index for s in segments):
        for combo in _occurrence_combos(index, segments):
            if all(combo[i][3] in combo[i + 1][3] for i in range(len(combo) - 1)):
                return (segments[-1], combo[-1], None)

    resolved = []
    for seg in segments:
        rid = _resolve_segment(seg, by_name, index)
        if not rid:
            resolved = []
            break
        resolved.append(rid)
    if resolved:
        for combo in _occurrence_combos(index, resolved):
            if all(combo[i][3] in combo[i + 1][3] for i in range(len(combo) - 1)):
                return (resolved[-1], combo[-1], None)
        if resolved[-1] in index:
            return (resolved[-1], index[resolved[-1]][0], "WRONG_PARENT")

    joined = "_".join(segments)
    for nid, metas in index.items():
        if nid.startswith(joined + "_"):
            return (nid, metas[0], None)
    return None


def check_text(text: str, version: str = DEFAULT_VERSION,
               taxonomy: list | None = None) -> dict:
    """Validasi semua kandidat VRT dalam teks. Return dict ringkas.

    ``ok`` False bila ada kandidat yang gagal resolve. Taxonomy bisa disuntik
    (test offline); bila None, dimuat dari cache/unduhan.
    """
    nodes = taxonomy if taxonomy is not None else load_taxonomy(version)
    index, by_name = index_nodes(nodes)
    results = []
    for lineno, tok in extract_candidates(text):
        match = check_token(tok, index, by_name)
        results.append({
            "line": lineno,
            "token": tok,
            "ok": match is not None,
            "wrong_parent": bool(match and match[2] == "WRONG_PARENT"),
            "path": match[1][3] if match else None,
            "priority": match[1][2] if match else None,
        })
    unmatched = [r for r in results if not r["ok"]]
    return {"checked": len(results), "results": results,
            "unmatched": unmatched, "ok": not unmatched}


def main(argv: list) -> int:
    args = [a for a in argv[1:] if not a.startswith("--")]
    version = DEFAULT_VERSION
    for i, a in enumerate(argv):
        if a == "--version" and i + 1 < len(argv):
            version = argv[i + 1]
    if len(args) != 1:
        sys.stderr.write("usage: vrt-check <report.md> [--version 1.19]\n")
        return 2
    try:
        with open(args[0], encoding="utf-8") as fh:
            text = fh.read()
    except OSError as exc:
        sys.stderr.write("ERROR: cannot read %s: %s\n" % (args[0], exc))
        return 2
    try:
        result = check_text(text, version)
    except VrtUnavailable as exc:
        sys.stderr.write("ERROR: %s\n" % exc)
        return 1
    for r in result["results"]:
        if r["ok"]:
            tag = "WRONG-PARENT" if r["wrong_parent"] else "OK"
            print("%-13s L%-4d %s -> %s (P%s)"
                  % (tag, r["line"], r["token"], r["path"], r["priority"]))
        else:
            print("FAIL          L%-4d %s — tidak ada di VRT v%s"
                  % (r["line"], r["token"], version))
    if not result["ok"]:
        print("RESULT: FAIL — %d node id tidak ada di taksonomi."
              % len(result["unmatched"]))
        return 1
    print("RESULT: PASS — semua node id ada di taksonomi (%d dicek)."
          % result["checked"])
    return 0
