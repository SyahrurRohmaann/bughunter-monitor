# 01 — Product Requirements Document

**Sistem:** Control plane untuk pipeline audit keamanan otonom. **Pendamping:** `control_plane_web_app_specification.md` (SPEC-A), `Addendum v1.1 — Master Brief Generasi Dokumentasi.md` (ADD-v1.1). **Status:** draf final untuk M0–M8. **Bahasa:** prosa Indonesia, identifier Inggris.

---

## 1. Latar Belakang

Pipeline audit sebelumnya berbentuk script filesystem dengan status tersebar di file JSON flat (`targets.json`, `state.json`) dan marker filesystem (`NEED_WORK`, `BLOCKED.md`). SPEC-A 1.1 mencatat empat masalah struktural `[SPEC]`:

1. **Split-Brain State** — konflik status antara file JSON flat dan SQLite (`control.db`).
2. **Zombie Process Leakage** — subproses turunan (headless browser, MCP node) tertinggal saat worker mati → OOM.
3. **Deadlock & Starvation** — target gagal menutup area terjebak re-queue tanpa henti.
4. **I/O Overhead** — penulisan ulang file JSON berukuran megabyte per event → lonjakan write I/O.

Verifikasi lapangan 2026-11-24 (`/tmp/o1_ab/scripts_post/`, workspace audit sesi agent lain — bukan jalur produksi) membuktikan masalah itu nyata: alur worker legacy memakai `BLOCKED.md` + `NEED_WORK` sebagai penanda status, koordinasi lewat file di `cache/scratch/coordination/handoffs`, dan gate deterministik G1–G11 hidup di skrip shell/Python 3.275+ baris tanpa terpusat `[DECISION V-16, V-17]`.

Permintaan pengguna 2026-11-24: program ini harus jadi **lebih efisien, controller lebih flexible, lebih aman** `[DECISION D-17, D-18, D-19]`.

## 2. Tujuan

- Satu sumber status (SSOT) di SQLite WAL `control.db`; tidak ada status di file flat `[SPEC]` (SPEC-A 1.2, aturan keras #1).
- Siklus proses deterministik: spawn process-group isolation, termination tuntas tanpa zombie `[SPEC]` (SPEC-A 3.2), diimplementasikan lewat `start_new_session=True` `[DECISION D-01]`.
- Quarantine otomatis dengan circuit breaker; target bermasalah tidak memblokir antrean lain `[SPEC]` (SPEC-A 1.2, 3.3).
- Gate persetujuan manusia untuk keputusan kritis (captcha manual, session auth, scope expansion) `[SPEC]` (SPEC-A 1.2, ADD 6.4).
- Efisiensi: koordinasi klaim deterministik di SQLite (claim lock, deteksi worker mati lewat heartbeat + fingerprint pid/start-time, breaker `consecutive_failures`, snapshot konfigurasi per run) `[DECISION D-12, F-18]`.
- Fleksibilitas: koordinasi worker lewat DB + WebSocket, bukan file marker; prompt worker dirender dari DB `[DECISION D-18]`.
- Keamanan: gate deterministic otomatis + hakim LLM independen; kredensial gate hanya sebagai `secret_ref` file `0600` di luar DB; redaksi otomatis saat ingest `[DECISION D-17, F-09]`.

## 3. Persona

| Persona | Deskripsi | Ref |
| --- | --- | --- |
| `operator` | Manusia tunggal yang mengoperasikan dashboard: approve gate, kill switch, tambah target | `[SPEC]` ADD 2 |
| `reviewer` | Men-triage temuan (verify/invalid/submit) | `[SPEC]` ADD 2 |
| `worker` | Proses agent loop milik CP (`python -m controlplane.agent.loop --run-id <id>`) yang mengaudit satu target lewat tool calling ke API OpenAI-compatible; konsumen API, bukan manusia | `[SPEC]` ADD 2, `[DECISION F-18]` |
| `verifier` | Proses terpisah `role='verifier'` yang mereproduksi PoC secara deterministik (replay `raw_request_response`); hakim independen memakai provider/model berbeda dari worker | `[DECISION D-05, F-21]` |
| `viewer` | Akses baca saja ke dashboard | `[SPEC]` ADD 2 |

Istilah `[SPEC]` ADD 2: **cycle** = satu eksekusi worker terhadap satu target dari spawn sampai exit; **run** = satu baris `worker_runs`; **gate** = titik berhenti yang butuh keputusan manusia atau mesin.

## 4. User Stories

Format acceptance criteria: Given/When/Then. Setiap kriteria dapat diuji lewat API atau DB. Ref = keputusan di `00-decision-log.md`.

### US-01 — Operator mendaftarkan target beserta scope

- **Given** operator memiliki token peran `operator`
- **When** `POST /api/targets` dengan `{ id, program_name, platform, asset_type, primary_host, in_scope_hosts[], login_required?, login_gate_note?, max_attempts? }`
- **Then** target tersimpan status `queued`, HTTP 201, event `target.status_changed` tercatat
- **Then** bila `id` sudah ada → HTTP 409; bila `id` tidak cocok `^[a-z0-9][a-z0-9-]{1,62}$` → HTTP 422

`[SPEC]` ADD 8.2, 6.1.

### US-02 — Operator melihat kanban target dan progres area

- **Given** terdapat target di berbagai status
- **When** operator membuka kanban dashboard
- **Then** 5 kolom `Queued | Active Processing | Blocked / Waiting Gate | Quarantined | Completed` `[SPEC]` SPEC-A 5.1
- **Then** tiap kartu menampilkan `progress_pct` (hanya area `closed` yang dihitung), attempt `n/max`, badge gate pending bila ada
- **Then** kolom berubah tanpa polling lewat WS pesan `state`

`[SPEC]` ADD 5, 6.2, 8.3, 10; `[DECISION D-14]`.

### US-03 — Operator menyelesaikan gate (captcha manual, session auth, scope baru)

- **Given** gate `pending` untuk `(target_id, gate_name)`
- **When** operator `POST /api/gate/approvals/{id}/resolve` dengan `{ decision: approved|rejected, resolution_data? }`
- **Then** approval menjadi `approved`/`rejected` (final, tidak bisa diubah), `resolution_data` tersimpan
- **Then** `approved` → target `blocked` → `queued`; `rejected` → target `quarantined` `[DECISION D-03, ADD 6.1/6.4]`
- **Then** event `gate.resolved` tercatat; gate pending > 10 menit auto-reject dengan event alasan timeout `[DECISION D-15]`

`[SPEC]` ADD 6.4, 8.2.

### US-04 — Operator menekan kill switch dengan konfirmasi dan semua proses mati tuntas

- **Given** `kill_switch_active=0`
- **When** operator `POST /api/control/switch` `{ key: kill_switch_active, value: 1, confirm: true }` (dialog ketik `KILL` di UI)
- **Then** semua process group worker dimatikan (`os.killpg`, SIGTERM → grace 5 dtk → SIGKILL → reap) `[SPEC]` ADD 7.4
- **Then** target `active` kembali `queued` **tanpa** penalti attempt; `gate/check` menjawab `deny`; event `critical` + `switch.changed` tercatat
- **Then** reset hanya lewat aksi operator eksplisit `[SPEC]` ADD 7.5

`[DECISION D-01]`.

### US-05 — Sistem mengkarantina target yang gagal berulang tanpa memblokir target lain

- **Given** siklus worker gagal (exit ≠ 0, kecuali 10) dan `attempt_count` mencapai `max_attempts`
- **When** orchestrator menerapkan circuit breaker
- **Then** target → `quarantined`, event `circuit_breaker_tripped` tercatat, target lain tetap diklaim
- **Then** siklus berakhir karena gate (exit 10) **tidak** dihitung kegagalan `[DECISION D-02]`

`[SPEC]` ADD 6.1, 3.3; `[DECISION D-12]` (breaker `consecutive_failures`).

### US-06 — Reviewer men-triage temuan dengan split view laporan dan raw request/response

- **Given** finding berstatus `draft` atau `verifying`
- **When** reviewer membuka Triage Deck
- **Then** split view: markdown laporan di kiri, raw request/response di kanan `[SPEC]` SPEC-A 5.1
- **Then** filter bug class + severity tersedia; aksi verify/invalid/submit sesuai peran
- **Then** `valid` hanya dapat diset oleh `verifier`/`operator` dan hanya bila `verification_proof` + `raw_request_response` tidak kosong; `verified_at` terisi otomatis `[SPEC]` ADD 6.3
- **Then** `invalid` → `verifying` hanya oleh operator (reopen)

`[SPEC]` ADD 5, 6.3, 8.2; aturan keras #4.

### US-07 — Operator melihat log realtime dan riwayat event

- **Given** event ditulis ke `pipeline_events`
- **When** operator membuka Log Stream
- **Then** event tampil < 2 detik setelah ditulis (metrik `[ASSUMPTION]` ADD 3), terminal-like, maksimal 2000 baris di memori
- **Then** filter severity, jeda auto-scroll, reconnect dengan backoff + `resume { since_id }` (backlog maks 500; sisanya lewat REST `/api/events`)
- **Then** teks dari event/finding di-escape (cegah XSS konten target) `[SPEC]` ADD 10

`[SPEC]` ADD 9, 10.

### US-08 — Sistem pulih otomatis setelah orchestrator crash tanpa proses yatim

- **Given** orchestrator restart dengan `worker_runs` berstatus `running`
- **When** daemon mulai
- **Then** untuk tiap run: cek `pgid` masih hidup → matikan + tandai `orphaned`; target `active` tanpa run hidup dihitung siklus gagal; emit `orchestrator.recovered` dengan jumlah yang dipulihkan `[SPEC]` ADD 7.6
- **Then** setelah kill/crash: nol proses yatim (metrik `[ASSUMPTION]` ADD 3)

`[DECISION D-12]` (fingerprint worker pid + start-time untuk kill aman anti PID-recycle).

### US-09 — Operator meminta ulang (requeue) target karantina

- **Given** target berstatus `quarantined`
- **When** operator `POST /api/targets/{id}/requeue` `{ reset_attempts: boolean }`
- **Then** target → `queued`; bila `reset_attempts=true` maka `attempt_count` direset 0 dan dicatat `[SPEC]` ADD 6.1

### US-10 — Operator mengatur switch scheduler (pause / drain) dengan konfirmasi

- **Given** scheduler aktif
- **When** operator set `scheduler_status=paused` atau `drain_mode=1`
- **Then** tidak ada klaim baru; `paused`: worker tetap hidup, `gate/check` jawab `hold`; `drain`: worker berjalan dibiarkan selesai, `gate/check` tetap `allow` untuk target aktif `[SPEC]` ADD 7.5
- **Then** event `switch.changed` tercatat dengan `agent_id = operator:<nama token>` `[SPEC]` ADD 8.1

### US-11 — Operator memantau pemakaian token dan rate limit dari header

- **Given** agent loop memanggil provider dan respons `chat/completions` memuat blok `usage` (bila provider mengirimkannya)
- **When** satu langkah model selesai
- **Then** token masuk/keluar dicatat ke `usage_counters` dan event `model.response` memuat `usage` `[DECISION F-18, F-19, OQ-3]`
- **Then** Global Control Header menampilkan window `tokens_in`, `tokens_out`, `requests`, dan `limit` bila tersedia `[SPEC]` ADD 5.1, 8.2 (`/api/usage`, `[OPEN: OQ-3]` nilai limit provider)
- **Then** bila provider tidak mengirim `usage`, angka tetap 0 dan UI tidak menampilkan nilai palsu

### US-12 — Verifier mereproduksi PoC secara deterministik dan mengisi bukti

- **Given** finding berstatus `verifying`
- **When** orchestrator men-spawn proses `role='verifier'` (`python -m controlplane.agent.loop`) dengan provider/model dari `role_settings.verifier`
- **Then** verifier memutar ulang `raw_request_response` secara deterministik terhadap host yang ada di `in_scope_hosts` target `[DECISION D-05]`; tool jaringan (`replay_finding`) wajib melewati validasi scope dan mencatat `target_host` + `in_scope` `[DECISION F-18]`
- **Then** verifier mengisi `verification_proof`; bila bukti kosong maka finding tidak dapat mencapai `valid` (invarian keras) `[SPEC]` ADD 6.3
- **Then** `verification_proof` + `raw_request_response` diverifikasi ulang oleh gate deterministic `evidence-locus` sebelum `valid` `[DECISION D-17]`
- **Then** bila hakim independen dipakai, ia berjalan sebagai run `role='verifier'` dengan `agent_config.mode='judge'` dan provider/model **berbeda** dari worker `[DECISION F-21]`

### US-13 — Worker mengajukan gate dan menunggu keputusan tanpa kehilangan siklus

- **Given** worker butuh intervensi (captcha, auth session, scope baru)
- **When** worker `POST /api/gate/approvals` `{ target_id, gate_name, required_action, context_data? }` lalu exit 10
- **Then** approval `pending` (409 bila duplikat pending), target → `blocked` **tanpa** penalti `attempt_count` `[DECISION D-02]`
- **Then** selama menunggu (termasuk saat `gate/check` jawab `hold`), worker tetap mengirim `worker.heartbeat` tiap 60 dtk `[SPEC]` ADD 7.3
- **Then** keputusan operator (US-03) atau auto-reject 10 menit (D-15) mengembalikan target ke siklus

### US-14 — Sistem menolak alat di luar `in_scope_hosts`

- **Given** target aktif memiliki `in_scope_hosts`
- **When** agent loop memanggil tool berjaringan (`run_tool` untuk nuclei/katana/httpx/naabu/bbot, `http_request`, `replay_finding`) terhadap host di luar scope — termasuk host yang diselipkan di `argv`
- **Then** guard sebelum eksekusi (`scope/validator.py` + `hosts_in_argv()`) menolak sebelum trafik dikirim, mencatat `scope.violation` severity error dan `tool_invocations.in_scope=0` tanpa `exit_code`, worker exit 20 `[SPEC]` ADD 7.2, 7.8; aturan keras #5
- **Then** tidak ada trafik keluar ke host di luar scope; lapisan kedua (egress allowlist level host) adalah defense in depth, bukan pengganti guard `[SPEC]` ADD 7.8, `[OPEN: OQ-8]`

### US-15 — Operator melakukan rescan target `completed`

- **Given** target berstatus `completed`
- **When** operator meminta rescan (requeue manual)
- **Then** target → `queued`, siklus audit baru dimulai `[SPEC]` ADD 6.1 (transisi `completed` → `queued`)

## 5. Pemetaan Fitur Bagian 5 SPEC-A

Setiap komponen UI SPEC-A 5.1 terpetakan ke minimal satu user story (kriteria acceptance PRD):

| Komponen SPEC-A 5.1 | User story |
| --- | --- |
| 1. Global Control Header (status orchestrator, kill switch, rate limit visualizer, token usage) | US-04, US-10, US-11, US-07 |
| 2. Target Pipeline Kanban (5 kolom, kartu progress %) | US-02, US-05, US-09, US-15 |
| 3. Interactive Gate / Approval Modal | US-03, US-13 |
| 4. Vulnerability Triage Deck (filter bug class, split view) | US-06, US-12 |
| 5. Realtime System Log Stream | US-07, US-08 |

## 6. Cakupan MVP

**Termasuk:** 15 user story di atas; 15 tabel `control.db` — 10 tabel inti (`targets`, `target_areas`, `pipeline_events`, `findings`, `gate_approvals`, `runtime_switches`, `worker_runs`, `api_tokens`, `usage_counters`, `schema_migrations`) + 5 tabel agent runtime (`model_providers`, `model_catalog`, `role_settings`, `agent_messages`, `tool_invocations`) `[DECISION F-18]`; 25 operasi REST di 21 path + WS `/ws` (`04-api-spec.md` + `openapi.yaml`); 5 komponen SPA React/Vite `[DECISION D-07]` dari `/`; 2 proses terpisah (`controlplane-api` + `controlplane-orchestrator`) `[SPEC]` ADD 4; deployment systemd 2 unit + timer backup `[ASSUMPTION]` ADD 11 (Q13); multi-platform bug bounty — `targets.platform` menerima `hackerone`, `bugcrowd`, `yeswehack`, `intigriti`, `vdp`, `independent`, `internal`, dengan penambahan platform baru via migrasi bernomor `[DECISION D-20]`.

**Tidak termasuk (non-goals):**

- Bukan platform multi-tenant `[DECISION]` ADD 3.
- Bukan pengganti tool scanner (nuclei, katana, httpx, naabu, bbot tetap dipakai; LLM hanya untuk penalaran, triage, drafting) `[SPEC]` ADD 3, aturan keras #8.
- Tidak mengirim laporan otomatis ke platform bounty pada MVP; `submitted` = penanda manual `[DECISION]` ADD 3 (Q11).
- Tidak menulis state pipeline ke sistem eksternal mana pun; `control.db` adalah satu-satunya SSOT `[SPEC]` ADD 3 (aturan keras #1).
- Bukan vault kredensial: kredensial gate hanya `secret_ref` ke file `0600` di luar DB, redaksi otomatis saat ingest `[DECISION F-09]`, `[OPEN: OQ-8]` mekanisme enkripsi opsional.
- Tidak ada auth multi-user lengkap: satu operator default, localhost + reverse proxy `[DECISION]` (Q5).

## 7. Metrik Sukses

`[ASSUMPTION]` ADD 3 (dapat diubah pengguna):

| Metrik | Target |
| --- | --- |
| Proses yatim setelah kill/crash | nol |
| Target hang terdeteksi | < 20 menit (heartbeat > 15 menit → timeout, ditambah margin deteksi tick 5 dtk) `[SPEC]` ADD 7.3 |
| Finding `valid` tanpa bukti (`verification_proof` + `raw_request_response`) | nol (diikat DB CHECK) |
| Event tampil di dashboard setelah ditulis | < 2 detik |

Metrik operasional tambahan (bukan dari ADD, `[ASSUMPTION]`): klaim dobol = nol (test race N thread); kill switch proses tuntas dalam grace 5 dtk + SIGKILL `[SPEC]` ADD 7.4; backlog WS resume maks 500 event `[SPEC]` ADD 9.

## 8. Aturan Keras yang Memengaruhi Produk

Diturunkan dari `AGENTS.md` (Bagian 4) dan ADD 13 — wajib terekam di UI/API:

1. Tidak ada status di file flat; semua persistensi SQLite WAL.
2. Spawn proses pakai process group (`start_new_session=True`); mati lewat `os.killpg(pgid, ...)`; dilarang `pkill -f` tanpa anchor.
3. Transisi state hanya lewat fungsi state machine terpusat; transisi ilegal → HTTP 409 + event `warn`.
4. Finding `valid` tanpa `verification_proof` + `raw_request_response` dilarang (DB CHECK).
5. Tool terhadap host di luar `in_scope_hosts` dilarang (wrapper validator; pelanggaran = `scope.violation` + exit 20).
6. Rahasia tidak pernah di log/DB/dokumen; kredensial gate hanya `secret_ref` file `0600`; redaksi otomatis saat ingest.
7. Perubahan skema hanya lewat migrasi bernomor di `schema_migrations`.
8. Toolchain deterministik tidak diganti LLM; `pipeline_events` append-only (trigger DB melarang UPDATE/DELETE).

## 9. Glosarium

Dari `[SPEC]` ADD 2: **cycle**, **run**, **gate**. Tambahan `[DECISION D-13, F-19]`: **event_type** = jenis terdaftar di registry (22 jenis); **switch** = tombol runtime di `runtime_switches`; **secret_ref** = referensi file rahasia di luar DB; **agent loop** = proses `python -m controlplane.agent.loop` yang memanggil provider OpenAI-compatible dengan tool calling `[DECISION F-18]`.

## 10. Referensi Keputusan dan Pertanyaan Terbuka

Keputusan yang mengikat PRD: D-01 (spawn), D-02 (exit 10 bukan kegagalan), D-03 (endpoint resolve), D-05 (verifier replay), D-06 (worker isi area), D-07 (React/Vite), D-08 (port 8791), D-12 (semantics koordinasi di SQLite), D-13 (registry event), D-14 (command push WS + gate/check), D-15 (gate auto-reject 10 menit), D-17 (gate deterministic + hakim independen), D-18 (koordinasi DB+WS), D-19 (kebijakan model tanpa uncensored), D-20 (multi-platform via enum CHECK + migrasi 002), **F-18 (engine eksekusi = agent loop CP; D-10/D-11/D-21/F-15/F-17a dibatalkan)**, F-19 (registry event agent runtime), F-21 (judge sebagai run `verifier`).

Pertanyaan terbuka yang masih memengaruhi PRD: OQ-2 tanggal cutover monitor-hub, OQ-3 nilai numerik limit provider (US-11), OQ-5 rotasi kredensial dashboard lama, OQ-8 mekanisme egress allowlist (US-14). Daftar lengkap di `docs/00-open-questions.md`.

> **OQ-10 TERTUTUP (2026-11-25, task TN6.6).** PRD ini sudah diselaraskan dengan pivot F-18: rujukan runtime LLM pihak ketiga (profil, `--usage-file`, `--query-file`) dihapus dari persona §3, US-11, US-12, US-14, §2, §6, dan §10. Konflik PRD ↔ 02/03/04/06 tidak lagi ada pada titik-titik tersebut. Bila dokumen lain menyebut perilaku berbeda, dokumen hasil pivot (F-18) tetap menang.
