"""Tes scope validator (hard rule #5) — TN1.3.

Fokus: pembuktian bahwa penolakan terjadi **sebelum** efek apa pun, dan bahwa
trik penyamaran host tidak meloloskan diri.
"""

import pytest

from controlplane.scope import validator as hv
from controlplane.scope.validator import (
    ScopeError,
    extract_host,
    host_in_scope,
    normalize_host,
    target_hosts,
)


@pytest.mark.parametrize("host,patterns,expected", [
    ("app.example.com", ["*.example.com"], True),
    ("a.b.example.com", ["*.example.com"], True),
    ("example.com", ["*.example.com"], False),          # apex bukan subdomain
    ("evil.com", ["*.example.com"], False),
    ("app.example.com.evil.com", ["*.example.com"], False),  # suffix attack
    ("APP.Example.COM", ["*.example.com"], True),      # case-insensitive
    ("app.example.com:8443", ["*.example.com"], True),  # port dibuang
    ("https://app.example.com/x", ["*.example.com"], True),
    ("app.example.com.", ["*.example.com"], True),      # trailing dot
    ("app.example.com", ["app.example.com"], True),
    ("xapp.example.com", ["app.example.com"], False),   # bukan glob
])
def test_host_in_scope_matrix(host, patterns, expected):
    assert host_in_scope(host, patterns) is expected


def test_userinfo_is_rejected_not_a_bypass():
    """`user@host` adalah trik klasik; harus DITOLAK, bukan dicocokkan."""
    with pytest.raises(ScopeError):
        normalize_host("user@app.example.com")
    # Lewat host_in_scope: gagal-tertutup.
    assert host_in_scope("user@app.example.com", ["*.example.com"]) is False
    assert host_in_scope("https://user:pw@app.example.com/", ["*.example.com"]) is False


def test_non_http_scheme_rejected():
    with pytest.raises(ScopeError):
        normalize_host("javascript:alert(1)")
    assert host_in_scope("file:///etc/passwd", ["*"]) is False


def test_wildcard_pattern_preserved_by_normalizer():
    """Normalisasi pola tidak boleh membuang '*' (regresi: dulu membuang)."""
    assert target_hosts(["*.example.com"]) == ["*.example.com"]
    assert target_hosts(["https://*.example.com:8443/path"]) == ["*.example.com"]


def test_invalid_policies_are_dropped_not_trusted():
    """Pola scope yang tidak sah dibuang: gagal-tertutup, bukan gagal-terbuka."""
    assert target_hosts(["user@evil.com", "", None, "*.ok.com"]) == ["*.ok.com"]


def test_ipv6_and_ipv4_normalized():
    assert normalize_host("[2001:db8::1]:443") == "2001:db8::1"
    assert host_in_scope("[2001:db8::1]", ["[2001:db8::1]"]) is True
    assert host_in_scope("10.0.0.1", ["10.0.0.0/8"]) is False  # CIDR bukan glob


def test_extract_host_prefers_explicit_target_host():
    assert extract_host({"target_host": "a.com", "url": "https://b.com"}) == "a.com"
    assert extract_host({"url": "https://b.com/x"}) == "https://b.com/x"
    assert extract_host({}) is None
    assert extract_host({"note": "sama sekali bukan host"}) is None


def test_apex_not_matched_by_wildcard_documented_behaviour():
    """Didokumentasikan: pemanggil harus mendaftar apex eksplisit."""
    assert host_in_scope("example.com", ["*.example.com"]) is False
    assert host_in_scope("example.com", ["*.example.com", "example.com"]) is True


# --- N29: hosts_in_argv tidak boleh salah baca nilai flag skalar --------------

def test_hosts_in_argv_lewatkan_nilai_flag_skalar():
    """`-d 3` / `-timeout 10` bukan host: dulu "3" jadi scope violation palsu."""
    argv = ["-u", "https://www.backblaze.com", "-d", "3", "-jc",
            "-no-color", "-silent", "-timeout", "10"]
    hosts = hv.hosts_in_argv(argv)
    assert hosts == ["https://www.backblaze.com"]


def test_hosts_in_argv_tetap_tangkap_host_penyusup():
    """Host asing setelah flag -u tetap tertangkap (aturan keras #5)."""
    argv = ["-u", "https://app.example.com", "-d", "2", "-u", "https://evil.com"]
    hosts = hv.hosts_in_argv(argv)
    assert "https://evil.com" in hosts


def test_hosts_in_argv_inline_value_flag_url():
    hosts = hv.hosts_in_argv(["-u=https://app.example.com", "-d=3"])
    assert hosts == ["https://app.example.com"]


# --- N32: wordlist berkoma bukan daftar host ---------------------------------

def test_wordlist_berkoma_tidak_dipecah_jadi_host():
    """`-w www,api,secure,...` adalah SATU file wordlist, bukan 20 host."""
    wordlist = "www,api,secure,help,s3,cdn,static,status,blog,admin"
    hosts = hv.hosts_in_argv(["-u", "https://backblaze.com", "-w", wordlist, "-mc", "200"])
    assert hosts == ["https://backblaze.com"]


def test_flag_daftar_host_tetap_dipecah_koma():
    """`-as a.com,b.com` memang daftar host -> keduanya diperiksa."""
    hosts = hv.hosts_in_argv(["-as", "app.example.com,evil.com"])
    assert hosts == ["app.example.com", "evil.com"]


def test_wordlist_yang_berisi_host_tunggal_tetap_diperiksa():
    """Satu token berbentuk host nyata tetap masuk pemeriksaan scope."""
    hosts = hv.hosts_in_argv(["-w", "https://evil.com/list.txt"])
    assert "https://evil.com/list.txt" in hosts


def test_nilai_scalar_bukan_host_dilewati():
    hosts = hv.hosts_in_argv(["-u", "https://app.example.com", "-mc", "200,301,302",
                              "-t", "50", "-silent"])
    assert hosts == ["https://app.example.com"]
