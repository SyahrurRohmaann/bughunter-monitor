# Egress allowlist — lapisan kedua scope guard (TN6.3)

> **Status: BELUM TERPASANG.** Semua konfigurasi di dokumen ini adalah
> **contoh** untuk dipasang operator di host. Tidak ada aturan firewall di repo
> ini dan tidak ada yang diklaim aktif. Yang sudah berjalan adalah lapisan
> pertama (validator aplikasi); lapisan kedua di sini belum diuji di host target.

## Mengapa lapisan kedua diperlukan

Lapisan pertama adalah `controlplane/scope/validator.py` + `controlplane/agent/tools.py`
(`hosts_in_argv()`): setiap tool `run_tool`/`http_request`/`replay_finding`
diperiksa terhadap `targets.in_scope_hosts` lewat glob, dan pelanggaran
menghentikan run dengan exit 20 tanpa mengeksekusi tool (aturan keras #5,
`tool_invocations.in_scope=0` wajib tanpa `exit_code` di DB — F-23/F-28).

Validator itu **kode yang berjalan di proses yang sama dengan agent**. Sebuah
bug di parser argv, tool baru yang lupa didaftarkan, atau binary yang menggali
host sendiri dari wordlist (mis. bbot menemukan subdomain lalu memindainya)
tidak melewati validator. Defense in depth menuntut batas yang tidak bergantung
pada agent: **kernel**.

Lapisan kedua menjamin: walau agent lolos dari validator, paket ke host di luar
`in_scope_hosts` tidak keluar dari host. Ini bukan pengganti validator —
validator tetap lapisan utama yang memberi pesan jelas dan exit code 20.

## Bentuk ancaman yang dicakup

| Vektor | Ditahan lapisan 2? |
| --- | --- |
| `nuclei -u https://evil.com` (argumen dibajak) | ya — koneksi ke IP di luar allowlist ditolak |
| Subdomain discovery → scan host di luar scope | ya, bila allowlist berbasis IP/domain target |
| Exfiltrasi hasil audit ke host penyerang | ya |
| SSRF dari target yang menunjuk balik ke internal | **tidak** — itu trafik masuk ke target, bukan egress |
| Agent memanggil `curl`/`python` langsung tanpa tool | ya, bila cgroup mencakup seluruh run |

## Opsi A — nftables per-cgroup (rekomendasi)

systemd membuat cgroup per unit; semua proses worker lahir di bawah
`controlplane-orchestrator.service` (spawn memakai `start_new_session=True`,
tetap di cgroup yang sama kecuali dipindah). Menandai cgroup itu dengan
`meta cgroup` membuat aturan berlaku untuk seluruh anak proses, termasuk yang
di-spawn nuclei/katana/bbot.

**Contoh** (JANGAN dijalankan buta — sesuaikan `CP_EGRESS_SET` dan isi set):

```nft
# /etc/nftables.d/controlplane-egress.nft  (contoh, belum terpasang)
table inet cp_egress {
    # Set berisi host dalam scope; diisi operator/skrip dari targets.in_scope_hosts.
    # Contoh isi manual: nft add element inet cp_egress in_scope { 203.0.113.10, 203.0.113.11 }
    set in_scope {
        type ipv4_addr
        flags interval
    }

    chain output {
        type filter hook output priority filter; policy accept;

        # Hanya proses di cgroup orchestrator yang dibatasi.
        meta cgroup "controlplane-orchestrator.service" jump cp_restrict
    }

    chain cp_restrict {
        # Loopback selalu boleh (API CP sendiri).
        oifname "lo" accept
        # DNS ke resolver lokal (diperlukan jika target diakses lewat nama).
        ip daddr 127.0.0.53 udp dport 53 accept
        ip daddr 127.0.0.53 tcp dport 53 accept
        # Host dalam scope.
        ip daddr @in_scope accept
        # Sisanya ditolak dan dicatat.
        log prefix "cp-egress-deny " level warn
        reject with icmpx type admin-prohibited
    }
}
```

Catatan penting:

- `meta cgroup` cocok dengan **path cgroup**, bukan nama unit. Verifikasi nama
  aktual dengan `systemctl show controlplane-orchestrator -p ControlGroup` lalu
  sesuaikan (`.../controlplane-orchestrator.service`).
- `set in_scope` harus disinkronkan dengan `in_scope_hosts`. Bila set kosong,
  **semua** egress diblokir — termasuk API provider LLM. Karena itu resolver
  provider (`base_url`) harus dimasukkan ke set atau dipisah ke chain tersendiri.
  Contoh pemisahan: chain `cp_restrict` menerima `ip daddr <provider-ip> tcp dport 443 accept`.
- Dengan `reject`, toolchain gagal cepat (connection refused) alih-alih
  menggantung sampai timeout — lebih mudah didiagnosis.
- Aturan ini tidak menghalangi trafik dari proses di luar cgroup (mis. operator
  `curl` manual). Itu disengaja: kita membatasi agent, bukan manusia.

## Opsi B — Docker network policy

Bila CP dijalankan dalam container (bukan default setelah F-18 — F-18 memilih
host + systemd), batasi lewat jaringan container:

```yaml
# contoh docker-compose, BELUM dipakai produksi
services:
  orchestrator:
    build: .
    command: python -m controlplane.cli orchestrator
    networks:
      - cp-internal
      - egress-limited
  egress-proxy:
    image: tinyproxy   # contoh: proxy yang memfilter berdasarkan allowlist
    networks:
      - egress-limited
      - public
networks:
  cp-internal:
    internal: true      # tidak ada rute keluar sama sekali
  egress-limited:
    internal: true
  public: {}
```

Pola yang benar adalah **proxy allowlist**: container agent hanya punya rute ke
proxy; proxy menolak CONNECT/HTTP ke host di luar `in_scope_hosts`. Tanpa proxy,
`internal: true` saja membuat toolchain tidak bisa keluar **sama sekali**
(termasuk ke provider LLM), yang mematikan agent.

## Verifikasi (wajib sebelum mengklaim "terpasang")

Jalankan dari host, dengan run yang aktif, **setelah** aturan dipasang:

```bash
# 1. Cek cgroup yang benar
systemctl show controlplane-orchestrator -p ControlGroup

# 2. Dari shell di cgroup yang sama (systemd-run --scope), uji egress
sudo systemd-run --scope --property=Slice=system.slice \
  curl -m 5 -sS https://example.org/ -o /dev/null -w '%{http_code}\n'
# Diharapkan: connection refused / timeout, BUKAN 200.

# 3. Uji host in-scope
sudo systemd-run --scope curl -m 5 -sS -o /dev/null -w '%{http_code}\n' \
  https://<host-dalam-scope>/
# Diharapkan: respons (200/301/403), bukan refused.

# 4. Uji satu run agent yang sengaja mencoba host di luar scope
#    (target dengan in_scope_hosts sempit, lalu tool run_tool ke evil.example)
# Diharapkan: run exit 20 DARI VALIDATOR; bila validator dilewati,
#             log `cp-egress-deny` muncul dan koneksi gagal.
```

**OQ-8 tetap terbuka** sampai langkah 2–4 dijalankan pada host nyata dan hasilnya
dicatat. Dokumen ini tidak menutup OQ-8.
