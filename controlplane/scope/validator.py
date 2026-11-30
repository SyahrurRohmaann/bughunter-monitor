"""Validator scope glob (hard rule #5) — gerbang WAJIB sebelum tool berjaringan.

Satu sumber kebenaran untuk pertanyaan "boleh tidak host ini disentuh?".
Dipakai dua tempat:

1. ``controlplane/agent/tools.py`` — sebelum ``run_tool``/``http_request`` dieksekusi.
2. ``controlplane/scope/wrappers/*`` (N2) — di depan binary toolchain.

Aturan yang ditegakkan di sini:

- Pencocokan **case-insensitive**, glob ``*`` per label DNS dan ``*.example.com``.
- ``*.example.com`` cocok dengan subdomain tapi **tidak** dengan ``example.com``
  itu sendiri (perilaku ``fnmatch``), jadi pemanggil yang ingin keduanya harus
  mendaftarkan keduanya. Ini disengaja: lebih baik menolak daripada meloloskan.
- Host di-*normalisasi* lebih dulu: port dibuang, trailing dot dibuang, IDN ke
  punycode, userinfo ditolak. Tanpa normalisasi, ``user@evil.com`` atau
  ``target.com.evil.com`` bisa menyamar.
- IP privat/loopback **tidak** otomatis lolos; hanya pola yang cocok yang lolos.

Fungsi publik yang stabil (dipakai N2, jangan ubah tanda tangan):

- :func:`normalize_host`
- :func:`host_in_scope`
- :func:`extract_host`
"""

from __future__ import annotations

import fnmatch
import ipaddress
import re
from urllib.parse import urlsplit

__all__ = [
    "ScopeError",
    "normalize_host",
    "host_in_scope",
    "extract_host",
    "hosts_in_argv",
    "looks_like_location",
    "target_hosts",
]

_LABEL_RE = re.compile(r"^[a-z0-9]([a-z0-9-]{0,61}[a-z0-9])?$")


class ScopeError(ValueError):
    """Argumen tidak bisa dipetakan ke host yang sah (bukan pelanggaran scope)."""


def normalize_host(raw: str | None) -> str:
    """Normalisasi host/URL menjadi bentuk kanonik lowercase tanpa port.

    Menerima ``"https://App.Example.com:443/path"``, ``"app.example.com:8443"``,
    ``"app.example.com."``. Menolak input yang menyamar:

    - userinfo (``user@host``) → :class:`ScopeError`; ini trik klasik untuk
      membuat host terlihat in-scope padahal bukan.
    - skema non-HTTP → :class:`ScopeError`.
    - host kosong → :class:`ScopeError`.

    Raises:
        ScopeError: bila host tidak dapat ditentukan dengan aman.
    """
    if raw is None:
        raise ScopeError("host kosong")

    text = str(raw).strip()
    if not text:
        raise ScopeError("host kosong")

    # Tolak skema berbahaya yang tidak memakai '//' (mis. "javascript:alert(1)",
    # "data:text/html,...", "file:/etc/passwd"). Tanpa ini, "javascript:alert(1)"
    # akan terbaca sebagai host "javascript" + port "alert(1)" — lolos diam-diam.
    _scheme_prefix = re.match(r"^([a-zA-Z][a-zA-Z0-9+.-]*):", text)
    if _scheme_prefix and "://" not in text:
        scheme = _scheme_prefix.group(1).lower()
        # Skema http/https tanpa '//' juga tidak sah untuk dijadikan host.
        if scheme in ("javascript", "data", "file", "ftp", "ws", "wss",
                      "gopher", "blob", "about", "mailto", "tel", "http", "https"):
            raise ScopeError(f"skema tidak didukung: {scheme}")

    # Ada skema eksplisit -> parse sebagai URL.
    if "://" in text:
        parts = urlsplit(text)
        if parts.scheme.lower() not in ("http", "https"):
            raise ScopeError(f"skema tidak didukung: {parts.scheme}")
        if parts.username or parts.password:
            raise ScopeError("userinfo pada URL ditolak")
        host = parts.hostname or ""
    else:
        # Tanpa skema: boleh "host", "host:port", atau "//host/path".
        if text.startswith("//"):
            parts = urlsplit("http:" + text)
            if parts.username or parts.password:
                raise ScopeError("userinfo pada URL ditolak")
            host = parts.hostname or ""
        else:
            # Buang path bila ada, lalu port.
            candidate = text.split("/", 1)[0]
            if "@" in candidate:
                raise ScopeError("userinfo pada host ditolak")
            if candidate.startswith("["):  # IPv6 literal
                end = candidate.find("]")
                if end == -1:
                    raise ScopeError("IPv6 literal tidak tertutup")
                host = candidate[1:end]
            else:
                host = candidate.split(":", 1)[0]

    host = host.strip().lower().rstrip(".")
    if not host:
        raise ScopeError("host kosong setelah normalisasi")

    # IPv6/IPv4 literal: pakai bentuk terkompresi agar perbandingan konsisten.
    try:
        return str(ipaddress.ip_address(host))
    except ValueError:
        pass

    # IDN -> punycode supaya pola ASCII tetap bisa mencocokkan.
    try:
        host = host.encode("idna").decode("ascii")
    except (UnicodeError, UnicodeDecodeError):
        raise ScopeError("host bukan IDN/DNS yang sah") from None

    if host.startswith(".") or ".." in host:
        raise ScopeError(f"host tidak sah: {host}")
    for label in host.split("."):
        if not label or len(label) > 63:
            raise ScopeError(f"label DNS tidak sah: {host}")
        if not _LABEL_RE.match(label):
            raise ScopeError(f"label DNS tidak sah: {label}")
    return host


def target_hosts(patterns) -> list[str]:
    """Normalisasi daftar pola scope.

    Pola wildcard ``*`` dipertahankan: normalisasi diterapkan pada bagian
    literalnya saja, karena :func:`normalize_host` menolak ``*`` sebagai label
    DNS. Pola yang benar-benar tidak sah dibuang (gagal-tertutup).
    """
    out: list[str] = []
    for p in patterns or []:
        if not isinstance(p, str):
            continue
        raw = p.strip()
        if not raw:
            continue
        if "*" in raw:
            # Normalisasi hanya bagian non-wildcard (buang skema/port/path).
            literal = raw.replace("*", "wildcardplaceholder")
            try:
                host = normalize_host(literal)
            except ScopeError:
                continue
            out.append(host.replace("wildcardplaceholder", "*"))
            continue
        try:
            out.append(normalize_host(raw))
        except ScopeError:
            continue
    return out


def host_in_scope(host: str, patterns) -> bool:
    """True bila ``host`` cocok dengan salah satu pola scope.

    ``host`` dinormalisasi lebih dulu; bila tidak sah, hasilnya **False**
    (gagal-tertutup, bukan gagal-terbuka).
    """
    try:
        candidate = normalize_host(host)
    except ScopeError:
        return False

    for pattern in target_hosts(patterns):
        # Pola tanpa wildcard: cocok persis.
        if "*" not in pattern:
            if candidate == pattern:
                return True
            continue

        # Pola wildcard: batasi agar '*' tidak melintasi titik pada pola
        # berbentuk "*.example.com" (fnmatch akan melintasinya).
        if pattern.startswith("*."):
            suffix = pattern[1:]  # ".example.com"
            if candidate.endswith(suffix) and candidate != suffix.lstrip("."):
                return True
            # "*.example.com" TIDAK mencocokkan "example.com".
            continue

        if fnmatch.fnmatchcase(candidate, pattern):
            return True
    return False


def extract_host(args: dict) -> str | None:
    """Ambil host dari argumen tool. Return None bila tool tidak berjaringan.

    Urutan: ``target_host`` eksplisit -> ``url``. Tidak pernah menebak dari
    teks bebas; bila tidak ada keduanya, pemanggil yang menentukan.
    """
    if not isinstance(args, dict):
        return None
    raw = args.get("target_host")
    if isinstance(raw, str) and raw.strip():
        return raw
    url = args.get("url")
    if isinstance(url, str) and url.strip():
        return url
    return None


# Flag yang nilainya adalah URL/host (ProjectDiscovery & umum).
_URL_VALUE_FLAGS = frozenset({
    "-u", "-target", "-host", "-domain", "-list", "-l", "-target-url",
    "--url", "--target", "--host", "--domain", "--list",
})

# Flag yang nilainya daftar domain DIPISAH KOMA (`-d a.com,b.com`). Hanya ini
# yang nilainya boleh dipecah koma. Flag lain (mis. `-w wordlist`) bisa berisi
# koma di DALAM satu token — memecahnya menghasilkan "host" palsu
# ("www,api,secure,...") dan scope violation bohong yang menghentikan worker.
_URL_LIST_FLAGS = frozenset({"-as", "-sa", "-dL", "-dlist"})

# Flag yang nilainya skalar non-host (kedalaman/thread/timeout/kode status/file).
# Nilainya tidak pernah dipecah koma; hanya dicek bila bentuknya host utuh.
_SCALAR_FLAGS = frozenset({
    "-d", "-depth", "-jc", "-silent", "-timeout", "-t", "-status-code",
    "-threads", "-c", "-rl", "-rate-limit", "-retries", "-bs", "-batch-size",
    "-l", "-list", "-limit", "-json", "-no-color", "-follow-redirects",
    "-tech-detect", "-title", "-server", "-sc", "-H", "-header",
    "-w", "-wordlist", "-mode", "-f", "-filter", "-mc", "-fc", "-m", "-o",
})


def hosts_in_argv(argv) -> list[str]:
    """Ekstrak SEMUA kandidat host dari argv tool (hard rule #5).

    Model bisa menyelipkan host di dalam ``args`` (mis. ``-u https://evil.com``)
    meski ``target_host`` sudah menyebut host yang sah. Semua nilai yang
    terlihat seperti URL/host dikumpulkan agar diperiksa, bukan hanya satu.

    Tiga aturan anti-false-positive (masing-masing pernah menghentikan worker
    dengan exit 20 padahal tidak ada host luar scope):
    - Nilai flag skalar (``-d 3``, ``-w wordlist.txt``) dilewati; hanya dicek
      bila bentuknya host utuh.
    - Pemecahan koma HANYA untuk flag daftar host (``-d``/``-as``); nilai
      wordlist yang mengandung koma diperiksa sebagai satu token.
    - Kandidat harus lolos :func:`normalize_host`; token rusak (koma, spasi,
      placeholder) dibuang, bukan dianggap pelanggaran.
    """
    out: list[str] = []
    if not isinstance(argv, (list, tuple)):
        return out
    items = [str(a) for a in argv]

    def _add(candidate: str, *, require_host: bool) -> None:
        candidate = candidate.strip()
        if not candidate:
            return
        if require_host and not looks_like_location(candidate):
            return
        out.append(candidate)

    i = 0
    while i < len(items):
        token = items[i]
        flag, sep, inline = token.partition("=")
        if flag in _SCALAR_FLAGS:
            value = inline if sep else None
            if value is None and i + 1 < len(items) and not items[i + 1].startswith("-"):
                value = items[i + 1]
                i += 1
            if value:
                _add(value, require_host=True)
            i += 1
            continue
        if flag in _URL_LIST_FLAGS:
            value = inline if sep else None
            if value is None and i + 1 < len(items) and not items[i + 1].startswith("-"):
                value = items[i + 1]
                i += 1
            for candidate in (value or "").split(","):
                _add(candidate, require_host=False)
            i += 1
            continue
        if flag in _URL_VALUE_FLAGS:
            value = inline if sep else None
            if value is None and i + 1 < len(items) and not items[i + 1].startswith("-"):
                value = items[i + 1]
                i += 1
            _add(value or "", require_host=False)
            i += 1
            continue
        if looks_like_location(token):
            _add(token, require_host=True)
        i += 1
    return out


def looks_like_location(token: str) -> bool:
    """True bila token tampak seperti URL/host (bukan flag, bukan angka)."""
    if not token or token.startswith("-"):
        return False
    if "://" in token:
        return True
    # host.tld atau host:port dengan setidaknya satu titik.
    bare = token.split("/", 1)[0]
    if "@" in bare:
        return True
    host = bare.split(":", 1)[0]
    return "." in host and " " not in host
