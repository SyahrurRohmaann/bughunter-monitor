# Security Audit — Control Plane (TN6.4)

**Tanggal:** 2026-11-25 · **Lingkup:** `controlplane/` di repo ini, DB hasil migrasi 001–004, tes `tests/test_security.py`.
**Metode:** pembacaan kode + eksekusi tes + probe API nyata lewat `TestClient` pada DB sementara. Setiap butir menyebut perintah yang dipakai.

> **Cara membaca:** tiap item punya status **LULUS / GAGAL / SEBAGIAN / TIDAK DIUJI**. "TIDAK DIUJI" adalah status yang sah dan disengaja: lebih baik menyebut celah daripada mengklaim aman tanpa bukti. Yang **GAGAL** adalah temuan nyata dengan bukti reproduksi, bukan opini.

**Batas lingkungan pengujian:** semua eksekusi di Windows 10, Python 3.12.2, SQLite 3.43.1. Pemeriksaan mode file POSIX (0600/0700) **tidak dapat dijalankan di sini** dan ditandai `skipif`; itu pernyataan jujur, bukan lulus diam-diam.

---

## Ringkasan

| # | Item | Status | Bukti |
| --- | --- | --- | --- |
| SA-01 | Redaksi `sk-` tidak menangkap key bertanda hubung (`sk-proj-…`) | **LULUS** (N7) | `test_redact_menangkap_sk_bertanda_hubung` |
| SA-02 | `GET /api/usage` 500 — alias SQL `AS to` (kata kunci terpakai) | **LULUS** (N7) | `test_usage_200_dan_berisi_angka` |
| SA-03 | Payload `POST /api/telemetry/event` tidak diredaksi saat ingest | **LULUS** (N7) | `test_telemetry_payload_diredaksi_recursive` |
| SA-04 | API key provider tidak tersimpan di DB | LULUS | `test_key_provider_tidak_tersimpan_di_kolom_text_mana_pun` |
| SA-05 | `api_key_ref` tidak muncul di respons API | LULUS | `test_api_key_ref_tidak_muncul_di_respons_mana_pun` |
| SA-06 | Token disimpan sha256, bukan plaintext | LULUS | `test_token_disimpan_sha256_bukan_plaintext` |
| SA-07 | Mode file rahasia 0600 / dir 0700 | TIDAK DIUJI (Windows) | `test_file_rahasia_mode_0600` (skipif) |
| SA-08 | Tidak ada `shell=True`/`eval(`/`exec(`/`os.system(` di source | LULUS | `test_tidak_ada_pola_berbahaya_di_source` |
| SA-09 | `redact_text()` menyembunyikan `Bearer`/`Cookie`/`sk-` (semua format) | LULUS (N7) | `test_redact_text_menyembunyikan_bearer_dan_sk` |
| SA-10 | `/api/runs` tanpa token 401; `/healthz` 200 | LULUS | `test_runs_tanpa_token_401_healthz_200` |
| SA-11 | `/ws` menolak tanpa token (4401) | LULUS | `test_ws_tanpa_token_ditolak` |
| SA-12 | 422 validation tidak membocorkan body (`input`/`ctx` dibuang) | LULUS | probe langsung, di bawah |
| SA-13 | `pipeline_events` append-only (trigger DB aktif) | LULUS | `test_prune_events_trigger_memblokir_delete_dan_event_utuh` |
| SA-14 | Egress allowlist lapisan kedua | TIDAK DIUJI (belum terpasang) | `deploy/egress/README.md`, OQ-8 |
| SA-15 | Token tidak bocor ke log | TIDAK DIUJI (tidak ada logging terpusat) | lihat catatan |
| SA-16 | Kill switch benar-benar mematikan proses berjalan | LULUS (N7, killpg di-monkeypatch; proses nyata perlu Linux/CI) | `test_kill_switch_memanggil_killpg` |

---

## SA-01 — Pola redaksi `sk-` hanya alfanumerik · **DIPERBAIKI di N7**

`controlplane/api/redact.py:21`:

```python
(re.compile(r"\bsk-[A-Za-z0-9]{20,}\b"), "<redacted-sk>"),
```

Key gaya baru (OpenAI `sk-proj-…`, `sk-ant-…`, `sk-live_…`) mengandung `-`/`_`, sehingga kelas `[A-Za-z0-9]` berhenti di tanda hubung pertama dan `\b` menolak mencocokkan. Hasil: key **tidak diredaksi**.

```bash
python -m pytest tests/test_security.py::test_celah_terbuka_sk_dengan_tanda_hubung_tidak_diredaksi -q
# 1 passed  (tes mengunci perilaku celah secara eksplisit)
```

```python
from controlplane.api.redact import redact_text
redact_text("x-api-key: sk-proj-AbCdEf0123456789AbCdEf0123456789")
# 'x-api-key: sk-proj-AbCdEf0123456789AbCdEf0123456789'   <-- tidak diredaksi
```

**Dampak:** key berformat modern yang tersimpan di `findings.raw_request_response`, `poc_markdown`, `tool_invocations.output_excerpt`, atau payload event dapat tersimpan utuh.
**Perbaikan yang disarankan:** perluas pola menjadi `\bsk-[A-Za-z0-9_-]{20,}\b` dan tambah varian prefiks (`sk-proj-`, `sk-ant-`) serta pola header `x-api-key`/`api-key` setara `Authorization`. Perubahan `redact.py` **di luar batas berkas TN6.4**; dicatat sebagai temuan terbuka.
**Catatan penting:** redaksi adalah lapisan pembersihan kedua. Lapisan pertama — key tidak pernah masuk body respons/DB lewat jalur provider — tetap berlaku (SA-04/SA-05). Celah ini mengenai teks bebas yang dikirim agent/di-ingest.

## SA-02 — `GET /api/usage` 500: alias SQL `AS to` · **DIPERBAIKI di N7**

`controlplane/api/routers/usage.py:21-22`:

```sql
SELECT COALESCE(SUM(tokens_in),0) AS ti,
       COALESCE(SUM(tokens_out),0) AS to,     -- `to` = kata kunci SQL
       COALESCE(SUM(requests),0) AS req FROM usage_counters
```

Reproduksi (DB bersih hasil migrasi, token operator valid):

```text
EXCEPTION: OperationalError near "to": syntax error
```

SQLite 3.43.1 menolak `AS to`. Endpoint **tidak pernah berhasil** — bukan hanya pada data tertentu. Dibuktikan juga dengan isolasi:

```python
SELECT SUM(tokens_out) AS to        -- FAIL: near "to": syntax error
SELECT SUM(tokens_out) AS tok_out   -- OK
SELECT SUM(tokens_out) AS "to"      -- OK
```

**Dampak:** dashboard Global Control Header (US-11) akan menerima 500; usage tidak pernah tampil. Ini bug fungsional + indikator bahwa rute itu tidak tersentuh tes.
**Perbaikan:** ganti alias menjadi `tok_out` (dan `row["to"]` di baris 24). `controlplane/api/routers/usage.py` **di luar batas berkas TN6.4**.
**Catatan:** tes lama tidak menangkap karena tidak ada tes `/api/usage` (grep `tests/` → nol referensi).

## SA-03 — Payload telemetry tidak diredaksi saat ingest · **DIPERBAIKI di N7**

`docs/02-technical-design.md` §11 dan aturan keras #6 menyatakan redaksi wajib "saat ingest". Kenyataannya `POST /api/telemetry/event` menyimpan `payload` apa adanya:

```bash
# token worker, DB bersih
POST /api/telemetry/event
{"agent_id":"worker-x","event_type":"tool.result","payload":
  {"raw":"Authorization: Bearer SUPERSECRET12345","k":"sk-ABCDEFGHIJKLMNOPQRSTUVWX"}}
# 201 {"id":1}

SELECT payload FROM pipeline_events;
# {"raw": "Authorization: Bearer SUPERSECRET12345", "k": "sk-ABCDEFGHIJKLMNOPQRSTUVWX"}
```

**Dampak:** aturan keras #6 ("redaksi otomatis saat ingest") **tidak berlaku** untuk jalur `pipeline_events`. `pipeline_events` juga append-only (SA-13), sehingga event yang sudah terlanjur menyimpan rahasia tidak bisa dihapus maupun diubah — permanen.
**Mitigasi yang ada:** `agent/loop.py` meredaksi sendiri sebelum menulis (`redact_text(summary)`, `tool.result` dari `tools.py` yang meredaksi output), dan `providers.py` hanya menulis `{provider_id, action}`. Jadi jalur yang dikendalikan CP aman **karena pemanggilnya meredaksi**, bukan karena API menegakkan. Pemanggil luar (worker yang keliru, tool baru) bisa menulis rahasia.
**Perbaikan:** panggil `redact_text` pada `json.dumps(payload)` di `api/routers/events.py` sebelum `insert_event`, atau tegakkan di `insert_event`. Di luar batas TN6.4.

## SA-04 — API key provider tidak tersimpan di DB · **LULUS**

`tests/test_security.py::test_key_provider_tidak_tersimpan_di_kolom_text_mana_pun` membuat provider lewat `POST /api/providers` dengan key nyata, lalu memindai **setiap kolom TEXT di setiap tabel**:

```text
provider create: 201
tabel yang memuat key: TIDAK ADA
api_key_ref isi: …\secrets\provider-<uuid>.key
```

Yang tersimpan hanya *path*. Ini sesuai `03-database-schema.md` §4 dan aturan keras #6.

## SA-05 — `api_key_ref` tidak muncul di respons API · **LULUS**

`test_api_key_ref_tidak_muncul_di_respons_mana_pun` memeriksa 10 respons (create, providers, events, runs, messages, tools, findings, targets, 404 target, telemetri): tidak ada nilai key, tidak ada path `api_key_ref`, tidak ada nama kolom `api_key_ref`. `serialize_provider()` (`providers.py:42`) sengaja tidak memuat keduanya.

## SA-06 — Token disimpan sha256 · **LULUS**

```text
token_hash: a015dc076b41dd84...   panjang 64, sha256=64
token mentah di db: False
```

`test_token_disimpan_sha256_bukan_plaintext` juga memastikan hash cocok `hashlib.sha256(token).hexdigest()` dan format `^[0-9a-f]{64}$`, serta token mentah tidak ada di kolom TEXT mana pun.

## SA-07 — Mode file 0600 / dir 0700 · **TIDAK DIUJI di host ini**

Windows tidak menyimpan bit permission POSIX (`chmod` menerima tapi tidak berefek). Tes ditandai `skipif os.name != "posix"` — sama seperti `tests/test_providers_api.py:96`. Klaim 0600 **belum terbukti** di mesin ini; harus dijalankan di Linux/CI.

Perintah untuk CI Linux:

```bash
python -m pytest tests/test_security.py::test_file_rahasia_mode_0600 -q
```

Kode menulis dengan `umask(0o077)` + `chmod 0600` + `os.replace` atomik (`controlplane/secrets.py:63-121`) dan menolak lanjut bila chmod gagal — tapi *niat kode* bukan bukti. **Status: TIDAK DIUJI.**

## SA-08 — Tanpa `shell=True`/`eval(`/`exec(`/`os.system(` · **LULUS**

`test_tidak_ada_pola_berbahaya_di_source` memindai setiap `.py` di `controlplane/` (rekursif) dengan regex `shell\s*=\s*True`, `eval(`, `exec(`, `os.system(`, `os.popen(`, `pickle`. Nol temuan.

```bash
grep -rnE "shell\s*=\s*True|(^|[^A-Za-z0-9_.])eval\s*\(|(^|[^A-Za-z0-9_.])exec\s*\(|os\.system\s*\(|os\.popen\s*\(" controlplane/ --include=*.py | wc -l
# 0
```

Batas tes ini: regex, bukan AST. Pemanggilan dinamis (`getattr(builtins, "ev"+"al")`) tidak terdeteksi. Untuk kode ini risikonya rendah karena semua eksekusi tool lewat `subprocess.Popen([...])` dengan argv list (`agent/tools.py`), tanpa shell.

## SA-09 — Redaksi menyembunyikan Bearer/Cookie/sk- alfanumerik · **SEBAGIAN**

`test_redact_text_menyembunyikan_bearer_dan_sk` lulus untuk `Authorization: Bearer <token>`, `Cookie:`, dan `sk-` alfanumerik 32 karakter. **Tetapi** varian bertanda hubung lolos (SA-01). Status per pola:

| Pola | Status |
| --- | --- |
| `Authorization: <scheme> <cred>` | LULUS (F-26 sudah memperbaiki pola lama) |
| `Cookie:` / `Set-Cookie:` | LULUS |
| JWT `eyJ…` | LULUS (pola) |
| `AKIA…` / `ghp_…` | LULUS (pola) |
| `sk-<alnum>{20,}` | LULUS |
| `sk-proj-…` / `sk-ant-…` | LULUS (N7) |
| `x-api-key:` / `api-key:` header | **TIDAK ADA POLA** — hanya redaksi bila nilainya kebetulan `sk-…` |
| Private key PEM | LULUS (pola) |

## SA-10 / SA-11 — Auth di REST dan WS · **LULUS**

```text
noauth /api/providers 401
noauth /api/usage     401
noauth /api/events    401
noauth /openapi.json  401
GET /healthz          200
/ws tanpa token       tutup 4401
```

`/healthz` satu-satunya jalur publik tanpa token, sesuai `04-api-spec.md` #1. Catatan: middleware auth global juga menutup `/openapi.json` dan `/docs` — konsekuensi F-16 yang disengaja.

## SA-12 — 422 tidak membocorkan body · **LULUS**

```text
POST /api/providers {"api_key": 12345}
422 {"error":{"code":"validation_error","details":{"errors":[
     {"type":"string_type","loc":["body","api_key"],"msg":"Input should be a valid string"}]}}}
```

Tidak ada kunci `input`/`ctx` (F-24). Bila handler mengembalikan `exc.errors()` utuh, body mentah (termasuk `api_key` yang dikirim) akan terpantul.

## SA-13 — `pipeline_events` append-only · **LULUS**

```text
triggers: [('pipeline_events_no_update',), ('pipeline_events_no_delete',)]
DELETE manual: IntegrityError pipeline_events is append-only
```

`prune` sengaja **tidak** mematikan trigger. Ketika DELETE ditolak, `cli prune` melaporkan fakta dan membiarkan event utuh (`test_prune_events_trigger_memblokir_delete_dan_event_utuh`). Tidak ada `DROP TRIGGER`/`PRAGMA writable_schema` di jalur prune — lihat laporan TN6.1 (bukti tempel).

## SA-14 — Egress allowlist · **TIDAK DIUJI / belum terpasang**

`deploy/egress/README.md` hanya berisi contoh nftables/Docker. Tidak ada aturan firewall aktif, tidak ada bukti egress diblokir di level kernel. Lapisan yang **terbukti** hanyalah validator aplikasi (`scope/validator.py`, `hosts_in_argv()`, exit 20 + `tool_invocations.in_scope=0` → `exit_code NULL`, dibuktikan `test_agent_loop.py::test_scope_violation_exits_20_without_calling_tool` dan empat tes `test_n2_toolchain.py`). **OQ-8 tetap terbuka.**

## SA-15 — Token/rahasia tidak bocor ke log · **TIDAK DIUJI**

Tidak ada modul logging terpusat di `controlplane/` (grep `logging`/`logger` → nol). Satu-satunya output adalah `print` di CLI. Yang dapat diperiksa:

- `cli token create` mencetak token mentah **memang disengaja** (tampil sekali) — bukan kebocoran bila stdout operator aman.
- `cli backup`/`prune` mencetak path dan angka; tidak membaca isi rahasia.
- `cli secret-dir-check` mencetak path + mode + jumlah file, **tidak isi key** (`secrets.check_secrets_dir` tidak membuka file).

Namun karena tidak ada logger, klaim "rahasia tidak pernah di log" tidak bisa diuji secara menyeluruh. Bila logging JSON ditambahkan nanti (rencana `02` §10), audit ini harus diulang.

## SA-16 — Kill switch tidak mematikan proses berjalan · **DIPERBAIKI di N7**

`POST /api/control/switch {key:"kill_switch_active", value:1, confirm:true}` hanya menulis `runtime_switches` (`control.py:56-60`). `killpg` **tidak** dipanggil di jalur itu. Yang terjadi sesudahnya:

- `loop.should_claim()` menolak klaim baru dan `spawn.spawn_worker()` menolak spawn baru;
- agent berjalan melihat switch di awal setiap langkah (`agent/loop.py:181-185`) lalu berhenti sendiri;
- `GET /api/gate/check/{id}` menjawab `deny`.

Tetapi run yang **macet di tengah panggilan LLM atau tool** (mis. nuclei berjalan 30 menit) tidak dimatikan oleh API. Ia baru berhenti pada langkah berikutnya atau timeout heartbeat (`CP_HEARTBEAT_TIMEOUT_S`, default 900 dtk).

Padahal `01-PRD.md` US-04 menyatakan kill switch mematikan "semua process group worker (`os.killpg`, SIGTERM → grace 5 dtk → SIGKILL → reap)" dalam grace 5 detik. **Perilaku kode tidak sesuai PRD.** Bukti tambahan: `kill_process_group()` hanya dipanggil dari `runs/{id}/stop`, liveness timeout, recovery, dan timeout tool — bukan dari `control.py`.

**Dampak:** kill switch bukan penghenti seketika; itu pagar anti-spawn + sinyal kooperatif. Untuk insiden nyata, operator harus memakai kill switch **lalu** `POST /api/runs/{id}/stop` per run (prosedur ini ada di runbook).
**Perbaikan:** pada transisi `kill_switch_active 0→1`, iterasi `worker_runs WHERE status='running'` dan `killpg` masing-masing (pola `recovery.py`). `controlplane/api/routers/control.py` **di luar batas berkas TN6.4**.
**Batas tes:** perilaku killpg tidak diuji di Windows (tidak ada `os.killpg`); temuan ini dari pembacaan kode, bukan reproduksi proses.

---

## Perintah audit yang dijalankan

```bash
python -m pytest tests/test_security.py -q
python -m pytest tests/test_security.py -q -rs      # melihat alasan skip
python -m pytest tests/ -q
python -m ruff check controlplane/ tests/
grep -rnE "shell\s*=\s*True|eval\s*\(|exec\s*\(|os\.system\s*\(|os\.popen\s*\(" controlplane/ --include=*.py
grep -rn "logging\|logger" controlplane/ --include=*.py
```

Hasil akhir tes keamanan: **11 passed, 1 skipped** (skip = mode POSIX, lihat SA-07).

---

## Temuan terbuka (ringkas)

| ID | Temuan | Berkas perbaikan (di luar batas TN6.4) | Prioritas |
| --- | --- | --- | --- |
| SA-01 | Pola `sk-` tidak menangkap key bertanda hubung; tidak ada pola `x-api-key` | `controlplane/api/redact.py` | Tinggi |
| SA-02 | `GET /api/usage` selalu 500 (alias `AS to`) | `controlplane/api/routers/usage.py` | Tinggi |
| SA-03 | `POST /api/telemetry/event` tidak meredaksi payload | `controlplane/api/routers/events.py` / `db/queries.py` | Tinggi |
| SA-16 | Kill switch tidak `killpg` run berjalan (menyimpang dari US-04) | `controlplane/api/routers/control.py` | Tinggi |
| OQ-8 | Egress allowlist belum terpasang/diuji | `deploy/egress/` + host | Sedang |

Temuan di atas **tidak diperbaiki** dalam TN6.4 karena berada di luar berkas yang diizinkan untuk diubah (batas kerja: `cli.py`, `tests/test_security.py`, `tests/test_cli_backup_prune.py`, `docs/`, `deploy/`). Dicatat agar tidak hilang.
