# 06 — Implementation Plan (Agent Runtime, N0–N6)

Format task: `ID | judul | estimasi | depends_on | file disentuh | Definition of Done (dapat dites)`. Estimasi hari-orang, tim 1 developer + AI agent (Q17). **Critical path** ditandai `(*)`. Total ≈ 34 hari `[ASSUMPTION]`.

Kontekstual: M0–M4 pada rencana lama **sudah dikerjakan** (scaffold, DB + migrasi 001/002, auth/API inti, state machine, orchestrator claim/spawn/kill/recovery/usage — lihat commit `T4.3/T4.5/T4.7/T4.8`). Rencana ini menggantikan M5–M8 dan menambahkan fondasi baru N0–N1 untuk agent runtime. Milestone lama yang masih relevan dipetakan di §Pemetaan.

Dependensi: `N0 → N1 → (N2 ‖ N3) → N4 → N5 → N6`. `N1` adalah gerbang termahal: tanpa loop yang jalan, N2/N3 tidak bisa diuji.

## N0 — Fondasi provider/model (gerbang: migrasi 003 idempoten + CRUD provider teruji) `(*)`

| ID | Judul | Est | Depends | File disentuh | DoD (dapat dites) |
| --- | --- | --- | --- | --- | --- |
| TN0.1 | Migrasi `003_agent_runtime.sql` | 1 | M4 | `controlplane/db/migrations/003_agent_runtime.sql` | `cli migrate` dua kali idempoten; 5 tabel + 3 kolom `worker_runs` ada; `schema_migrations` berisi baris 3 |
| TN0.2 | Tes invarian DDL baru | 1 | TN0.1 | `tests/test_ddl_agent_runtime.py` | pytest lulus: `UNIQUE(run_id, seq)` menolak duplikat; `tool_calls` non-JSON ditolak; `role='tool'` tanpa `tool_call_id` ditolak; `in_scope=0` + `exit_code` ditolak; `run_tool` tanpa `target_host` ditolak; semua nilai enum salah ditolak |
| TN0.3 | Penyimpanan API key (`api_key_ref`) | 1 | TN0.1 | `controlplane/secrets.py`, `controlplane/cli.py` | key ditulis atomik ke `CP_SECRETS_DIR/provider-<id>.key`; mode file `0600` (tes `stat`); gagal tulis → tidak ada row provider; key tidak muncul di `pipeline_events`/log (tes grep log) |
| TN0.4 | Provider CRUD API | 1.5 | TN0.3 | `controlplane/api/routers/providers.py`, `schemas.py`, `main.py` | GET tidak pernah mengembalikan key/ref (tes menyapu seluruh body); POST 201 tanpa key; PATCH menulis ulang file; DELETE dipakai role → 409 `provider_in_use`; nama duplikat → 409 |
| TN0.5 | Provider test + katalog model | 1 | TN0.4 | `controlplane/api/routers/providers.py`, `controlplane/agent/client.py` (bagian `GET /models`) | provider uji palsu mengisi `model_catalog`; gagal koneksi → 502 tanpa key di body; `fetched_at` terisi |
| TN0.6 | Role settings API | 1 | TN0.4 | `controlplane/api/routers/settings.py`, `schemas.py` | PATCH role valid → row tersimpan; `model_id` tak ada di katalog → 422; respons `applies_to=next_runs`; event `settings.changed` tercatat |
| TN0.7 | Registry event baru | 0.5 | - | `controlplane/db/registry.py` | 6 jenis baru (`agent.step`, `model.request`, `model.response`, `tool.result`, `provider.changed`, `settings.changed`) diterima `POST /api/telemetry/event`; jenis tak dikenal tetap 422 |
| TN0.8 | `worker_runs` menerima snapshot | 0.5 | TN0.1, M4 | `controlplane/orchestrator/spawn.py` | INSERT run menulis `provider_id/model_id/agent_config`; `agent_config` tidak memuat rahasia (tes assert key absen) |

## N1 — Agent runtime (gerbang: loop jalan ke provider tiruan, scope guard menolak) `(*)`

| ID | Judul | Est | Depends | File disentuh | DoD |
| --- | --- | --- | --- | --- | --- |
| TN1.1 | Klien OpenAI-compatible | 1.5 | TN0.3 | `controlplane/agent/client.py` | `POST {base_url}/chat/completions` dengan `messages`+`tools`+Bearer dari file; parsing `choices[].message.tool_calls`; timeout → error terklasifikasi; key tidak pernah masuk log/exception message |
| TN1.2 | Registry tool + skema JSON | 1 | TN0.1 | `controlplane/agent/tools.py` | 8 tool terdaftar dengan JSON Schema; args invalid → hasil error tool (bukan crash); nama tool di luar enum → error terkontrol |
| TN1.3 | Scope guard sebelum tool | 1 | TN1.2, `scope/validator.py` | `controlplane/agent/tools.py`, `controlplane/scope/validator.py` | `run_tool`/`http_request` ke host di luar scope → tidak dieksekusi, `tool_invocations(in_scope=0, exit_code=NULL)`, event `scope.violation`, exit 20 |
| TN1.4 | Loop inti + transkrip | 2 | TN1.1, TN1.2 | `controlplane/agent/loop.py`, `controlplane/agent/prompt.py` | provider tiruan (server HTTP lokal) 3 step: `agent_messages` seq 0..N unik & berurutan; exit 0 pada `finish`; exit 30 saat `max_steps` habis |
| TN1.5 | Entry point spawn | 0.5 | TN1.4, M4 | `controlplane/orchestrator/spawn.py`, `controlplane/agent/__main__.py` | spawn menjalankan `python -m controlplane.agent.loop --run-id <id>`; `start_new_session=True` tetap; pgid tersimpan; tes probe `subprocess` masih lulus (isolasi tidak bisa dimatikan pemanggil) |
| TN1.6 | Kontrak exit + gate/heartbeat | 1 | TN1.4 | `controlplane/agent/loop.py`, `tools.py` | `request_gate` → target `blocked` + exit 10 tanpa penalti (tes breaker); `heartbeat` memperbarui `last_heartbeat_at`; kill switch saat loop → `killed` bukan `failed` |
| TN1.7 | Redaksi + potong output | 0.5 | TN1.4 | `controlplane/api/redact.py`, `controlplane/agent/tools.py` | output tool mengandung `Authorization: Bearer ...`/`sk-...` → tersimpan `[REDACTED]`; `output_excerpt` ≤ 8 KiB |
| TN1.8 | Tes end-to-end agent | 1 | TN1.5..TN1.7 | `tests/test_agent_loop.py` | provider tiruan + toolchain tiruan: run `succeeded` dengan transkrip + `tool_invocations` lengkap; run pelanggaran scope `failed` exit 20 + event |

## N2 — Tool eksekusi nyata di Ubuntu (gerbang: binary terpasang, tool menghasilkan output nyata) 

| ID | Judul | Est | Depends | File disentuh | DoD |
| --- | --- | --- | --- | --- | --- |
| TN2.1 | Pemasangan binary toolchain | 1 | N1 | `deploy/install-toolchain.sh` | `nuclei katana httpx naabu bbot` ada di `/usr/local/bin` dan `--version` jalan di host Ubuntu (VPS 2026-11-24: belum terpasang) |
| TN2.2 | Eksekusi `run_tool` argv-only | 1.5 | TN2.1, TN1.3 | `controlplane/agent/tools.py` | allowlist binary; tanpa `shell=True`; argumen URL/host diekstrak & divalidasi ulang; timeout membunuh process group tool (`start_new_session`); exit code + durasi tercatat |
| TN2.3 | `http_request` | 1 | TN1.3 | `controlplane/agent/tools.py` | request ke host in-scope dikirim dan respons tersimpan (dipotong + diredaksi); host luar scope → exit 20 |
| TN2.4 | Hasil tool ke LLM | 0.5 | TN2.2 | `controlplane/agent/tools.py`, `loop.py` | hasil besar dipotong + diberi penanda "data, bukan instruksi"; `tool.result` event tercatat |
| TN2.5 | Smoke test pada target uji internal | 1 | TN2.2..TN2.4 | `tests/manual/smoke_toolchain.md` | satu run pada host uji internal menghasilkan ≥1 area + transkrip tool nyata; tidak ada trafik keluar ke host luar scope (log egress) |

## N3 — Verifier + gates + judge (gerbang: tidak ada jalur ke `valid` tanpa bukti) `(*)`

| ID | Judul | Est | Depends | File disentuh | DoD |
| --- | --- | --- | --- | --- | --- |
| TN3.1 | Findings ingest + redaksi | 1 | M3 | `controlplane/api/routers/findings.py` | ingest → `draft`; kredensial → `secret_ref`; log bersih |
| TN3.2 | Invarian status finding | 1 | TN3.1 | `controlplane/db/transitions.py` | `valid` tanpa proof+raw_rr → 409; `verified_at` otomatis; `invalid→verifying` hanya operator |
| TN3.3 | Verifier sebagai agent loop | 2 | N1, TN3.2 | `controlplane/verifier/replay.py`, `agent/loop.py` | spawn `role=verifier` dengan `role_settings.verifier` (provider/model berbeda dari worker); replay `raw_request_response` via `http_request`; `verification_proof` terisi |
| TN3.4 | Gate deterministic | 1.5 | TN3.3 | `controlplane/verifier/gates.py` | quarantine/novelty/ledger/credential/template/evidence-locus jalan tanpa file marker; gate gagal → status tetap `verifying` + event |
| TN3.5 | Judge independen | 1 | TN3.4 | `controlplane/verifier/judge.py` | PATCH `role_settings/judge` menunjuk provider/model berbeda; run judge menolak bila provider sama dengan worker (422/tes) |
| TN3.6 | Tes jalur `valid` | 1 | TN3.4, TN3.5 | `tests/test_verifier_agent.py` | tidak ada kombinasi API/DB yang membuat finding `valid` tanpa proof+raw_rr (property test/loop skenario) |

## N4 — WebSocket (tidak terpengaruh pivot)

| ID | Judul | Est | Depends | File disentuh | DoD |
| --- | --- | --- | --- | --- | --- |
| TN4.1 | `/ws` auth + hello/ping/pong | 1 | M2 | `controlplane/api/ws.py` | tanpa auth 5 dtk → tutup 4401; ping 20 dtk |
| TN4.2 | Tail events + broadcast | 1 | TN4.1 | `controlplane/api/ws.py` | tail `id > last_id` tiap 500 ms; DB SSOT tanpa broker; event `agent.step` tampil < 2 dtk |
| TN4.3 | subscribe/resume/backpressure | 0.5 | TN4.2 | `controlplane/api/ws.py` | resume `since_id` backlog ≤ 500; antrean > 1000 → putus |
| TN4.4 | `state { entity: "run" }` | 0.5 | TN4.2, N1 | `controlplane/api/ws.py` | panel run menerima `{run_id, status, step, last_tool}` tanpa polling |
| TN4.5 | Tes WS | 0.5 | TN4.3 | `tests/test_ws.py` | resume tidak ada event hilang; latensi < 2 dtk |

## N5 — SPA (gerbang: alur end-to-end di browser)

| ID | Judul | Est | Depends | File disentuh | DoD |
| --- | --- | --- | --- | --- | --- |
| TN5.1 | Scaffold React/Vite + serve dari `/` | 1 | N0 | `controlplane/web/` | build disajikan `/`; `/api/*` tetap terautentikasi (F-16) |
| TN5.2 | Panel provider & model | 1.5 | TN0.4..TN0.6 | `controlplane/web/src/Providers.tsx` | form provider (key write-only, tidak ditampilkan kembali); tombol test menampilkan daftar model; PATCH role menampilkan `applies_to=next_runs` |
| TN5.3 | Kontrol worker | 1 | TN5.2, N4 | `controlplane/web/src/Runs.tsx` | daftar run + status + start/stop/pause; stop memanggil `POST /api/runs/{id}/stop`; kill switch dialog ketik `KILL` |
| TN5.4 | Agent step viewer | 1 | TN5.3, TN1.4 | `controlplane/web/src/AgentTrace.tsx` | pesan + tool call dari `/runs/{id}/messages` & `/tools`; `in_scope=false` ditandai merah; live update via `state` run |
| TN5.5 | Kanban + gate modal | 1 | TN5.1, N4 | `controlplane/web/src/Kanban.tsx`, `GateModal.tsx` | kartu progress/attempt/badge gate; field sensitif di-mask |
| TN5.6 | Triage deck + log stream | 1 | TN5.1, N4 | `controlplane/web/src/Triage.tsx`, `LogStream.tsx` | split view markdown/raw rr; log 2000 baris, filter severity, reconnect+resume |
| TN5.7 | E2E browser | 1 | TN5.4..TN5.6 | `controlplane/web/e2e/` | alur daftar provider → set role → start run → lihat step → gate resolve → selesai |

## N6 — Hardening (gerbang: checklist keamanan + runbook)

| ID | Judul | Est | Depends | File disentuh | DoD |
| --- | --- | --- | --- | --- | --- |
| TN6.1 | Backup/retensi/prune | 1 | N0 | `controlplane/cli.py`, `deploy/*.timer` | backup harian 14 salinan; event 30 hari (kecuali error/critical); usage 90 hari; transkrip run lama dipangkas kecuali run dengan finding valid/submitted |
| TN6.2 | systemd units | 1 | N1, N4 | `deploy/controlplane-api.service`, `controlplane-orchestrator.service` | `Restart=on-failure`; `KillMode=control-group`; `EnvironmentFile` dengan `CP_SECRETS_DIR`; proses anak ter-reap setelah restart |
| TN6.3 | Egress allowlist | 1 | N2 | `deploy/egress/` | toolchain tidak bisa keluar ke host di luar scope walau agent mencoba (uji dengan target di luar scope) |
| TN6.4 | Audit keamanan | 1 | N1..N5 | `docs/security-audit.md`, `tests/test_security.py` | checklist: tidak ada key di DB/log/respons; mode 0600; token sha256; escape UI; tanpa eval/exec; tidak ada `shell=True` |
| TN6.5 | Runbook | 1 | TN6.4 | `docs/runbook.md` | prosedur: ganti provider/key, provider down, runaway agent, kill, recovery, backup restorasi |
| TN6.6 | Selaraskan `01-PRD.md` dengan pivot | 0.5 | N1 | `docs/01-PRD.md` | US-11/US-12/US-14, persona §3, §2, §10 tidak lagi merujuk runtime LLM lama; menutup OQ-10 (F-22) |

## Critical path

`TN0.1 → TN0.3 → TN0.4 → TN1.1 → TN1.2 → TN1.4 → TN1.5 → TN1.6 → TN2.2 → TN3.3 → TN3.4 → TN5.4 → TN6.4` (13 task). N2 dan N3 boleh berjalan paralel setelah N1.

## Pemetaan dari rencana lama

| Lama | Baru |
| --- | --- |
| M5 (findings + verifier) | N3 (verifier kini agent loop dengan `role_settings.verifier`) |
| M6 (WebSocket) | N4 (identik) |
| M7 (SPA) | N5 (ditambah panel provider/model + agent trace) |
| M8 T8.1 (scope wrapper) | TN1.3 + TN2.2 + TN6.3 |
| M8 T8.2–T8.5 | N6 |
| D-10 (kontrak worker `hermes chat`) | **dibatalkan** oleh F-18; diganti kontrak `python -m controlplane.agent.loop` (`02` §7) |

## Bukti penutup gerbang (Definition of Done repo)

- `pytest tests/ -x` lulus, termasuk tes transisi ilegal, race klaim, kill cucu, recovery, auth per peran, WS resume, invarian `valid`, invarian agent runtime (N0.2), scope guard (N1.3), loop dengan provider tiruan (N1.8).
- `ruff check controlplane/ tests/` bersih.
- `python -c "import yaml; yaml.safe_load(open('docs/openapi.yaml'))"` sukses.
- Tidak ada referensi runtime LLM lama sebagai mesin aktif di `controlplane/**`; tidak ada API key di DB/log/dokumen.
- `docs/00-decision-log.md` diisi bila ada penyimpangan; `docs/00-open-questions.md` diperbarui bila `[OPEN]` baru muncul.

---

# Lanjutan (N17–N18)

N7–N16 dikerjakan bertahap dan terdokumentasi di riwayat commit + `docs/00-decision-log.md` (F-30 dst). Dua milestone berikut melanjutkan penomoran dengan format tabel yang sama.

## N17 — Prompt discovery khusus: universal + injeksi per kategori target

Latar: discovery saat ini deterministik murni (feed bugcrowd + probe + ranking, `orchestrator/discovery.py`); pilihan `model_id` di wizard hanya tercatat untuk audit tanpa consumer. Role `triage` di `role_settings` ada tapi belum dipakai kode mana pun. Milestone ini menghadirkan prompt khusus mencari target: satu template universal yang di-inject blok spesifik sesuai kategori target yang dipilih operator — LLM untuk penalaran kandidat (sah sesuai aturan keras #8), feed + probe + ranking tetap deterministik, dan setiap kandidat LLM tetap lolos scope validator sebelum masuk `candidate_targets`.

| ID | Judul | Est | Depends | File disentuh | DoD (dapat dites) |
| --- | --- | --- | --- | --- | --- |
| TN17.1 | Migrasi `008_discovery_prompts.sql` | 0.5 | N15 | `controlplane/db/migrations/008_discovery_prompts.sql` | `cli migrate` dua kali idempoten; tabel `discovery_prompts (id, category, template, is_universal, created_at, updated_at)` ada; seed 1 baris universal (`is_universal=1`, `category=NULL`); `schema_migrations` berisi baris 8 |
| TN17.2 | Modul render prompt discovery | 1 | TN17.1 | `controlplane/orchestrator/discovery_prompts.py` | render = template universal + blok injeksi per kategori; placeholder `{platform}`, `{category}`, `{hints}` terisi dari DB; placeholder tersisa → error terkontrol (pola guard D-18); kategori tak dikenal → fallback universal saja |
| TN17.3 | Consumer role `triage` | 1.5 | TN17.2, N0 | `controlplane/orchestrator/discovery.py`, `controlplane/agent/client.py` | `role_settings.triage` tidak diset → discover jalankan jalur feed saja (tanpa LLM, tidak error); diset → panggil provider via klien yang sama dengan judge/worker; hasil kandidat LLM difilter scope validator sebelum INSERT `candidate_targets` (host luar scope → event `scope.violation`, kandidat dibuang); provenance `source='llm-triage'` + `discovery_run_id` tersimpan |
| TN17.4 | API + wizard kategori | 1 | TN17.3 | `controlplane/api/routers/targets.py`, `controlplane/web/src/pages/Kanban.tsx` | `POST /api/targets/discover` menerima `category` (opsional, divalidasi terhadap kategori yang punya blok injeksi); wizard kirim kategori pilihan operator; tanpa kategori → universal saja (tidak 422) |
| TN17.5 | Tes end-to-end discovery prompt | 1 | TN17.4 | `tests/test_n17_discovery_prompt.py` | provider tiruan: kategori terpilih menghasilkan prompt ter-render berisi blok injeksi; kandidat LLM di luar scope tidak masuk `candidate_targets`; role triage kosong → hanya feed; invarian: tabel `targets` tetap tak tersentuh sebelum import |

## N18 — Login password operator (pengganti panel token)

Latar: panel login SPA saat ini minta token API mentah (`App.tsx`, `localStorage.cp_token`); verifikasi `api_tokens.token_hash` sha256 (`api/auth.py`). Token operator berpraktik "123456" rapuh dan tidak punya rotasi ramah. Milestone ini mengganti panel token menjadi username + password: password di-hash (salt + KDF, bukan sha256 polos), login menukar kredensial dengan session token `api_tokens` yang tetap disimpan sha256, dan ganti password tersedia di Settings. Aturan keras #6 tetap: tanpa plaintext di DB/log/dokumen.

| ID | Judul | Est | Depends | File disentuh | DoD (dapat dites) |
| --- | --- | --- | --- | --- | --- |
| TN18.1 | Migrasi `009_operator_auth.sql` + hash util | 0.5 | N16 | `controlplane/db/migrations/009_operator_auth.sql`, `controlplane/api/passwords.py` | tabel `operator_users (id, username, password_hash, created_at, updated_at)` ada; idempoten; `passwords.py`: hash+salt KDF (pbkdf2/argon2), verify konstan-waktu; plaintext tidak pernah tersimpan (tes assert kolom tidak mengandung password) |
| TN18.2 | Endpoint auth password | 1 | TN18.1 | `controlplane/api/routers/auth.py`, `controlplane/api/auth.py` | `POST /api/auth/login` username+password benar → session token `api_tokens` (role operator) dikembalikan sekali, hash tersimpan; salah → 401 tanpa membocorkan field; tanpa akun terdaftar → 401 sama; `POST /api/auth/password` wajib password lama benar → 403 bila salah; event `settings.changed` tercatat |
| TN18.3 | CLI set-password | 0.5 | TN18.1 | `controlplane/cli.py` | `python -m controlplane.cli set-password` membaca password dari stdin tanpa echo; akun pertama dibuat/updated; idempoten |
| TN18.4 | SPA login + ganti password | 1 | TN18.2 | `controlplane/web/src/App.tsx`, `controlplane/web/src/pages/Settings.tsx` | panel login minta username + password (bukan token); sukses → simpan `cp_token` hasil login; `GET /api/auth/me`-gagal → logout; Settings punya form ganti password (lama + baru 2x); kelas CSS baru lolos `check:css` |
| TN18.5 | Tes auth password | 1 | TN18.4 | `tests/test_n18_password_login.py` | login benar/salah/akun-tak-ada; ganti password: lama salah → 403, lama benar → token lama tetap valid (atau di-revoke, sesuai keputusan F) dan login password baru lulus; rate-limit percobaan gagal tercatat (event `warn`); tidak ada plaintext di DB/log |

## Critical path lanjutan

`TN17.1 → TN17.2 → TN17.3 → TN17.4 → TN17.5`; `TN18.1 → TN18.2 → TN18.4 → TN18.5`. N17 dan N18 independen — boleh paralel.
