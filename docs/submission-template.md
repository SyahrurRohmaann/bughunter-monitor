# Submission Template — Autonomous & Manual Bug Bounty Report

Template ini WAJIB diikuti untuk setiap report yang masuk `Submission/valid/`.
Seluruh *gate* pada Appendix A–E wajib lolos (0 pelanggaran) sebelum report dikirim.

- **Bahasa Report**: **Bahasa Inggris** (lugas, teknis, tanpa bunga kata/drama AI).
- **Internal Notes / Metadata**: Boleh menggunakan bahasa operator, namun **jangan pernah menyertakan path lokal internal atau kalimat defensif** ke dalam kotak deskripsi publik Bugcrowd.
- **Prinsip Utama Triage (BLUF - Bottom-Line Up Front)**: Triager harus langsung memahami **(1) apa celahnya, (2) di mana letak kodenya/endpoint-nya, dan (3) bagaimana data bocor/dampak nyatanya tercapai** dalam 30 detik pertama membaca **Summary**.

---

# BAGIAN 1: INTERNAL PRE-FLIGHT METADATA (Jangan Ditempel Mentah ke UI Publik)

Bagian di bawah ini digunakan untuk pelacakan internal, validasi otomatis (`vrt_check.py`, `CRON_CONTRACT.md`), dan audit sebelum submit. Saat mengirim ke Bugcrowd, masukkan VRT, CVSS, dan Target ke *field* bawaan platform Bugcrowd, bukan sebagai tabel besar yang memenuhi awal deskripsi report.

## Target

| Field | Value |
|---|---|
| Program | `<slug>` |
| Asset | `<host / repo @ commit / artifact filename + SHA-256>` |
| Scope group | `<dari brief>` |
| Out-of-scope check | `<konfirmasi tidak masuk excluded list>` |

## Testing details

| Field | Value |
|---|---|
| Date | `<YYYY-MM-DD>` |
| Researcher | `rayhumror@bugcrowdninja.com` |
| Header sent | `X-Bugcrowd-Research: rayhumror@bugcrowdninja.com` |
| Request count | `<unique attempts / total requests / wall time>` |
| Test accounts | `<role: none / USER_A / USER_B / local-admin-instance>` |

## VRT

| Field | Value |
|---|---|
| VRT node | `<id atau path dari VRT resmi — WAJIB diverifikasi, lihat Appendix D>` |
| VRT priority | `<P1-P5, dari node itu>` |
| VRT version | `v1.19` |

**Dilarang mengarang node.** Sebuah VRT node id adalah identifier mesin: ia ada di taksonomi resmi atau klaimnya salah. Report yang menulis `sensitive_information_disclosure.visible_debugging_or_diagnostic_information` sudah pernah dikirim — node itu tidak ada di VRT versi apa pun, dan triager menangkapnya. Jalankan `vrt/vrt_check.py` sebelum submit (Appendix D).

## CVSS v4.0

| Field | Value |
|---|---|
| Vector | `CVSS:4.0/AV:N/AC:L/AT:N/PR:N/UI:N/VC:H/VI:H/VA:H/SC:N/SI:N/SA:N` |
| Base score | `<dihitung dengan library cvss, jangan estimasi>` |
| Rationale | `<kenapa tiap metrik dipilih — pastikan sesuai bukti PoC, jangan overclaim>` |

```bash
python3 -c "from cvss import CVSS4; c=CVSS4('<vector>'); print(c.base_score)"
```

## Duplicate & Consolidation Statement (WAJIB)

Menurut tiga prinsip Bugcrowd (*touch the code pay the bug; similar != same; many != systemic*):

- **Kandidat dalam kelas ini**: `<jumlah instance yang ditemukan>`
- **Tes satu fix**: `<fix pada instance A apakah menutup instance B? ya/tidak, dan alasannya>`
- **Keputusan**: `<dipisah jadi N report karena tiap instance butuh perubahan sendiri / disatukan karena satu fix menutup semuanya>`
- **Systemic?**: `<ya/tidak. Kalau ya, sebutkan proteksi yang tidak ada di mana pun dan bukti cakupannya>`
- **Instance yang dilaporkan di report ini**: `<daftar endpoint/parameter/class, atau "semua instance karena systemic">`

Kalau satu report memuat beberapa instance, cantumkan daftar endpoint/lokasi terdampak di bagian **Vulnerable Component** pada body report supaya triage tidak menandainya sebagai duplikat dari laporan lain.

## AI Disclosure (Wajib hanya jika program mensyaratkan secara eksplisit)

> AI tools were used at any stage of this research or in writing this report.

Rincian:
- **Manual**: `<locate source files, execute curl/PoC against shipped binary, verify via API, map WAF boundary>`
- **AI-assisted**: `<source auditing, drafting this report>`

---

# BAGIAN 2: TRIAGER-FACING REPORT BODY (Format Standar untuk Bugcrowd)

Gunakan struktur di bawah ini untuk isi laporan yang dibaca oleh triager.

## Title

`[Vulnerability Class] in <component/endpoint/class> allows <concrete impact>`

- Contoh Web/API: `Stored XSS in NFT metadata external_url allows session theft on explorer.hemi.xyz`
- Contoh Whitebox/Plugin: `SSRF via 3xx Redirect in PgpKeyServerLoader allows internal HKP key ID extraction`

## Summary

Tulis dalam **1 paragraf padat (3–4 kalimat)** dengan rumus:
1. **Apa yang rusak & di mana**: Sebutkan komponen, endpoint, atau nama class beserta baris kodenya.
2. **Mekanisme & Saluran Eksfiltrasi**: Jelaskan bagaimana input diproses dan bagaimana data keluar ke penyerang (terutama jika respons tidak langsung tampil di HTTP response penyerang).
3. **Dampak nyata yang terbukti**: Apa yang berhasil didapatkan penyerang pada PoC di bawah (tanpa kata sifat kosong dan tanpa melebih-lebihkan dampak).

*Catatan: Jangan pernah membuka Summary dengan definisi umum seperti "SSRF is a vulnerability that..."*

## Vulnerable Component & Prerequisites

Ringkas konteks teknis agar triager langsung tahu kondisi pengujian:

- **Asset / Version**: `<URL target / Nama paket atau file .jar + SHA-256>`
- **Vulnerable Location**: `<HTTP Endpoint ATAU File.java:Line>`
- **Attacker Role / Precondition**: `<Unauthenticated / Authenticated Free User / Requires Admin to verify external URL>`

## Technical Root Cause (Khusus Whitebox / Source Code / Binary; Opsional untuk Blackbox Murni)

Jika Anda memiliki akses ke *source code* atau *compiled artifact* (`.jar`, `.js`, binary), urutkan alur data dari *source* ke *sink* secara presisi:

1. `<File.ext:Line>` — `<Bagaimana input atau respons eksternal diterima>`
2. `<File.ext:Line>` — `<Logika validasi atau redirect yang dilewati>`
3. `<File.ext:Line>` — `<Eksekusi sink / pengiriman data internal kembali ke host penyerang>`

## Steps to Reproduce

Langkah harus konkret, *self-contained*, dan langsung bisa dijalankan oleh triager dalam waktu singkat.

### Opsi A: Target Web / API (Blackbox)
Sertakan perintah `curl` mentah beserta *response* aslinya:

```bash
curl -i -s -k -X GET \
  -H 'X-Bugcrowd-Research: rayhumror@bugcrowdninja.com' \
  'https://target/path?id=<value>'
```

```http
HTTP/2 200
content-type: application/json

{"id":"...","email":"victim@example.com"}
```

*Khusus BOLA/IDOR*: WAJIB sertakan *3-way differential* (`USER_A` baseline, `USER_B` exploit, `UNAUTH` control) sesuai `CRON_CONTRACT.md` §4.5.

### Opsi B: Target Whitebox / Plugin / Library (Packaged Artifact)
- **WAJIB menjalankan class/binary asli dari vendor** (misalnya me-load file `.jar` asli ke dalam `classpath`), **bukan** menulis ulang logika plugin menggunakan *standard library* bahasa pemrograman.
- Gunakan payload/data yang merepresentasikan protokol asli (bukan string buatan seperti `"pwned"` atau `"secret"`).
- Tampilkan *output* di sisi aplikasi berdampingan dengan *access log* di sisi server penyerang:

```bash
# Compile and run against the shipped artifact
javac -cp "target-plugin.jar:." ExploitPoc.java
java -cp "target-plugin.jar:." ExploitPoc
```

```text
=== Target Class Loaded ===
file:/path/to/target-plugin.jar (SHA-256: <hash>)

=== Attacker Listener Log ===
GET /callback?leaked_data=<real_extracted_value> HTTP/1.1
```

## What is Disclosed / Extracted

Sebutkan secara spesifik field, record, atau nilai yang bocor/termodifikasi berdasarkan hasil PoC di atas. Jangan menulis klaim abstrak seperti *"arbitrary sensitive internal data"* jika PoC hanya membocorkan struktur data tertentu (misalnya *HKP key ID* atau *user email*).

## Impact

Jelaskan dampak konkret bagi aplikasi atau pengguna berdasarkan bukti yang **sudah berhasil dieksekusi** pada Steps to Reproduce.

### WAJIB: Attacker Profile

Tetapkan posisi penyerang secara jujur dan konsisten dengan PoC:

```text
Attacker profile:
  Position:             <unauthenticated internet user | registered free user |
                         paying customer | partner/integrator | admin testing 3rd-party URL>
  Prerequisites:        <apa yang harus dimiliki/dilakukan lebih dulu: akun,
                         invite, kredensial, interaksi admin>
  Capability:           <apa yang BISA dilakukan dari posisi itu: kirim request
                         arbitrary, baca response, terima HTTP callback di access log>
  NOT assumed:          <apa yang TIDAK dimiliki: kredensial korban, akses layar/UI admin,
                         MITM posisi, akses jaringan internal>
  First realistic step: <langkah pertama yang benar-benar dilakukan penyerang
                         dengan profil di atas — harus sesuai dengan Step 1 pada PoC>
```

Aturan Attacker Profile:
1. **Posisi harus paling rendah yang terbukti mencapai temuan.**
2. **`NOT assumed` wajib diisi** untuk menegaskan batas kepercayaan (*trust boundary*) yang dilanggar (contoh: pada kasus *blind/indirect SSRF*, tegaskan bahwa penyerang tidak memiliki akses ke layar UI Admin, melainkan membaca datanya dari *HTTP access log* miliknya sendiri).
3. **Konsisten dengan Steps to Reproduce.** Jika PoC memerlukan admin mengklik tombol *Verify*, jangan klaim `Position: unauthenticated internet user` tanpa menjelaskan skenario pemicunya.

### WAJIB: Attacker-Path Completeness Gate

Setiap langkah rantai serangan harus memiliki label `EVIDENCE:` yang merujuk langsung pada hasil pengujian di atas.

```text
1. <Langkah 1 yang dilakukan penyerang> (EVIDENCE: <rujuk ke request/log pada Steps to Reproduce atau nama file attachment>)
2. <Langkah 2 pemrosesan oleh target> (EVIDENCE: <rujuk ke baris kode / output terminal / status code>)
3. <Langkah 3 dampak/eksfiltrasi tercapai> (EVIDENCE: <rujuk ke data yang diterima di listener penyerang / response body>)
```

Aturan Ketat Gate Ini:
1. **Setiap langkah bernomor di seksi Impact WAJIB memiliki label `EVIDENCE:`** (atau `NOT DEMONSTRATED:` saat masih berupa draf internal).
2. **ATURAN STOP-SUBMIT**: Jika ada langkah krusial untuk mencapai dampak keamanan yang masih berstatus `NOT DEMONSTRATED:`, **JANGAN SUBMIT REPORT TERSEBUT**. Di mata triager Bugcrowd, satu mata rantai utama yang `NOT DEMONSTRATED` berarti seluruh report adalah *theoretical / no concrete impact* (N/A). Cari buktinya sampai berstatus `EVIDENCE:`, atau batalkan pengiriman.
3. **Jangan melakukan *Self-Sabotage* di Body Report**: Jangan membuat daftar panjang berjudul *"What I do not claim"* atau *"What I withdraw"* di laporan awal. Fokuslah 100% pada apa yang **berhasil** Anda buktikan, dan pastikan Anda tidak melebih-lebihkan klaim sejak awal.

### WAJIB: Impact Floor

Sebelum submit, uji dengan satu kalimat: **"Sebagai penyerang, saya berhasil ___."**
- Jika kalimatnya hanya berbunyi *"membantu proses reconnaissance"*, *"memudahkan phishing"*, *"mendapatkan status HTTP 401 dari metadata server"*, atau *"melanggar best practice"* tanpa ada data/aksi nyata yang berhasil ditembus — **GATE GAGAL**. Jangan disubmit.

## Scope Notes / Testing Boundaries (Opsional — Hanya Jika Diperlukan)

Jika ada batasan lingkungan pengujian yang **wajib** diketahui triager agar mereka bisa mereproduksi temuan (misalnya: pengujian dilakukan pada *local instance* karena kita tidak boleh mengubah konfigurasi *keyserver* di *production* milik pelanggan), tulis dalam 1–2 kalimat netral yang profesional.
- *Benar*: `Tested against the shipped snotify-jira-4.2.0.jar in a local test environment to avoid altering production keyserver configurations.`
- *Salah (Jangan ditulis)*: `I could not prove full RCE or credential theft because IMDS returned 401.` (Kalimat seperti ini memancing penolakan N/A).

## Remediation

Berikan 1–2 poin perbaikan teknis yang spesifik pada kode/konfigurasi (misalnya: *Disable automatic and manual 3xx redirect following in `ClassName.java:Line`, and validate resolved IP addresses against RFC1918/loopback ranges before connecting*).

## Attachments

Simpan file bukti di `/opt/data/profiles/joni/attachment/<project_name>/` untuk verifikasi internal, namun **di dalam body report yang dikirim ke Bugcrowd, tulis nama filenya saja** (jangan tampilkan path lokal `/opt/data/profiles/joni/...` ke triager):

```markdown
**Attachments**:
- `<filename_1>`: <penjelasan singkat isi file dan cara menjalankannya>
- `<filename_2>`: <penjelasan singkat isi file>
```

*(Catatan internal operator: path penyimpanan lokal `/opt/data/profiles/joni/attachment/<project_name>/<filename>` tetap wajib ada di disk dan diverifikasi dengan Appendix C3 sebelum submit).*

---

# Appendix A — Anti-Slop & Anti-AI Tone Gate (WAJIB 0 Hit Sebelum Submit)

Triager sangat alergi terhadap gaya bahasa LLM yang dramatis, defensif, atau penuh tanda pisah (*em-dash*). Jalankan kedua pemeriksaan `grep` ini sebelum submit:

```bash
# 1. Cegah kosakata klise AI dan gaya bahasa retoris/debat
grep -nEi 'devastating|heart pounding|drunk on|rather than|not only|seamlessly|robust solution|leverage|delve|comprehensive|it.s not .* but|both halves of|neither is the channel|is now moot|what i withdraw|what i do not claim|let alone' <report.md>
```

```bash
# 2. Prose em-dash (—) DILARANG di dalam kalimat penjelasan (hanya boleh di tabel internal)
grep -n '—' <report.md> | grep -v '^|'
```

Aturan Gaya Bahasa Tambahan:
- Jangan gunakan kalimat pasif berbelit-belit atau metafora.
- Jangan memulai paragraf dengan kalimat retoris seperti *"Importantly, one might wonder how..."* atau *"Crucially, this is not merely..."*. Gunakan kalimat aktif langsung: *"In step 2, `PgpKeyServerLoader` sends the parsed `keyId` to `this.keyServer`..."*

# Appendix B — Quality Gate Checklist

- [ ] VRT node + priority sesuai VRT v1.19 (dan tidak melebih-lebihkan *severity*)
- [ ] **`vrt/vrt_check.py <report.md>` exit 0** (Appendix D) — node id ada di taksonomi resmi
- [ ] CVSS dihitung dengan library `cvss`, dan metrik `VC`/`VI`/`VA` sesuai dengan data yang benar-benar berhasil diekstrak/dimodifikasi di PoC
- [ ] Steps to Reproduce reproducible (raw curl + response, atau eksekusi langsung *shipped binary/JAR* milik vendor)
- [ ] Zero False-Positive Gate lolos (`CRON_CONTRACT.md` §4)
- [ ] Duplicate check sudah dijalankan (`CRON_CONTRACT.md` §6)
- [ ] Request count akurat (cek tidak ada probe orphan)
- [ ] Path lokal `/opt/data/profiles/joni/...` sudah dihapus dari teks publik yang akan ditempel ke UI Bugcrowd
- [ ] Remediation ada, singkat, dan menunjuk ke komponen/baris kode yang tepat
- [ ] Anti-slop grep (Appendix A) menghasilkan 0 hit

# Appendix C — Anti-N/A Gate (WAJIB)

Alasan penolakan Bugcrowd yang memicu appendix ini:
1. *"Unable to identify any security impact... only contains text-based claims."*
2. *"Your standalone PoC demonstrates that Java's HTTP client follows redirects, but does not establish that an attacker can extract information from internal services through the target application."*
3. *"The HTTP 401 response from the instance metadata endpoint does not demonstrate that any credentials were obtained."*

Jalankan seluruh pemeriksaan di bawah ini sebelum submit. Satu gagal = **JANGAN SUBMIT**.

## C1. Attacker-Path Terlabel & Bebas dari Langkah Teoretis

Setiap langkah bernomor di **seksi Impact** harus punya label `EVIDENCE:`, dan untuk report yang siap dikirim, hitungan `NOT DEMONSTRATED:` harus **0**.

```bash
# Ekstrak HANYA seksi Impact (antara '## Impact' dan '## Scope Notes' atau '## Remediation'),
# lalu hitung langkah vs label EVIDENCE di dalamnya
awk '/^## Impact/{f=1;next} /^## (Scope Notes|Remediation)/{f=0} f' <report.md> > /tmp/impact.txt
grep -cE '^[0-9]+\. ' /tmp/impact.txt          # jumlah langkah
grep -cE 'EVIDENCE:' /tmp/impact.txt           # jumlah bukti nyata (HARUS SAMA dengan jumlah langkah)
grep -cE 'NOT DEMONSTRATED:' /tmp/impact.txt   # HARUS 0 untuk report yang akan disubmit!
```

## C2. Impact Floor Check

```bash
# Frasa yang menandakan temuan informasional atau asumsi tanpa bukti
grep -nEi 'useful for|can be used for|may (help|assist|aid)|facilitat|reconnaissance value|best practice|defense in depth|hardening' <report.md>
```

## C3. Verifikasi Integritas File & Hash

Setiap angka, ukuran byte, dan hash SHA-256 di body report harus cocok 100% dengan file di disk:

```bash
grep -oE '[a-f0-9]{64}' <report.md> | while read h; do
  echo "claim: $h"
done
# Verifikasi manual terhadap file di /opt/data/profiles/joni/attachment/<project_name>/:
sha256sum /opt/data/profiles/joni/attachment/<project_name>/*
```

Pastikan juga:
- [ ] Semua file PoC yang dilampirkan dapat dikompilasi dan dijalankan tanpa error (`javac`/`python3`/`bash`).
- [ ] Nama class di dalam file `.java` cocok dengan instruksi kompilasi yang ditulis di report.

# Appendix D — VRT Wajib dari Taksonomi Resmi (WAJIB)

## D1. Jalankan Checker Sebelum Submit

```bash
python3 coordination/vrt/vrt_check.py <report.md>
```

Exit code: `0` = semua node id ada di taksonomi, `1` = ada node yang tidak ada, `2` = usage error / taksonomi tidak bisa dimuat.

## D2. Tiga Bentuk Penulisan yang Diterima

| Bentuk | Contoh | Catatan |
|---|---|---|
| id langsung | `` `detailed_server_configuration` `` | paling aman |
| path id | `` `sensitive_data_exposure/visible_detailed_error_page/detailed_server_configuration` `` | tiap segmen harus id nyata dan bersarang |
| path penuh SSRF | `` `server_security_misconfiguration/server_side_request_forgery_ssrf/internal_data_exposure` `` | gunakan sub-node yang sesuai dengan bukti eksfiltrasi |

## D3. Node yang Sering Dikira Ada, Tapi Tidak

| Yang ditulis report | Kenyataan di VRT 1.19 |
|---|---|
| `sensitive_information_disclosure.visible_debugging_or_diagnostic_information` | tidak ada. Gunakan: `sensitive_data_exposure/visible_detailed_error_page/detailed_server_configuration` (P4) |
| `improper_authentication/.../lack_of_brute_force_protection` | tidak ada. Gunakan: `broken_access_control/username_email_enumeration/non_brute_force` (P4) |
| `sensitive_data_exposure/pii` | tidak ada. Gunakan: `sensitive_data_exposure/disclosure_of_secrets/pii_leakage_exposure` |
| `broken_access_control/other` | tidak ada. Untuk CSRF: `cross_site_request_forgery_csrf` |
| `server_side_injection/ssrf` | induk salah. Gunakan: `server_security_misconfiguration/server_side_request_forgery_ssrf` |

## D4. Cara Memperbarui Cache Taksonomi

```bash
curl -sS -o coordination/vrt/vrt_1.19.json \
  https://bugcrowd.com/vulnerability-rating-taxonomy/1.19.json
```

# Appendix E — Whitebox, SSRF & Indirect Exfiltration Gate (Pelajaran dari Rebuttal Triage)

Gunakan checklist ini setiap kali melaporkan celah berbasis *source code/binary review*, SSRF, *redirect following*, atau fitur yang berada di balik halaman konfigurasi Admin:

1. **Dilarang Menulis Synthetic Re-implementation PoC**:
   Jika menguji aplikasi/plugin terpaket (seperti `.jar`, paket Python/Node, binary), PoC **wajib** me-load artifact asli milik vendor ke dalam `classpath`/runtime dan memanggil metode aslinya. Menulis kode mandiri yang hanya mendemonstrasikan fungsi bawaan bahasa (misalnya membuat koneksi `HttpURLConnection` sendiri) akan langsung ditolak triager.
2. **Buktikan Perilaku Kustom Aplikasi vs Default Runtime**:
   Jika celah melibatkan *redirect* atau *parsing*, tunjukkan bahwa perilaku tersebut berasal dari cabang kode milik vendor (misalnya dengan mematikan *default redirect* bawaan runtime dan membuktikan kode vendor tetap mengeksekusi *redirect* tersebut).
3. **Jelaskan Saluran Eksfiltrasi (*Exfiltration Channel*) di Paragraf Pertama**:
   Jika respons dari layanan internal diproses oleh aplikasi dan hasil UI-nya hanya tampil di layar Administrator, Anda **wajib** membuktikan bagaimana sebagian data dari respons internal tersebut dikirim kembali ke luar (misalnya terkopi ke parameter URL pada *request* tahap kedua ke server penyerang).
4. **Jangan Klaim HTTP 401/403 sebagai Credential Theft**:
   Mendapatkan respons HTTP `401 Unauthorized` atau `403 Forbidden` dari endpoint internal (seperti AWS IMDSv2) hanya membuktikan *network reachability* (Blind SSRF), **bukan** pencurian kredensial. Fokuskan PoC dan klaim dampak hanya pada layanan/format protokol yang benar-benar berhasil diekstrak datanya oleh *parser* aplikasi target.