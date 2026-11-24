# 06 — Implementation Plan

Format task: `ID | judul | estimasi | depends_on | file disentuh | Definition of Done (dapat dites)`. Estimasi hari-orang, tim 1 developer + AI agent `[DECISION]` Q17. **Critical path** ditandai `(*)`. Total ≈ 41 hari `[ASSUMPTION]`.

Dependensi utama `[SPEC]` ADD 14: M0 → M1 → M2 → M3 → (M4, M5, M6 paralel) → M7 → M8. Item 🔴 ADD 12 terjawab sebelum: M3 (Q4, Q5), M4 (Q3, Q16), M5 (Q6) — status di `00-open-questions.md`.

## M0 — Scaffold (gerbang: `make test` jalan kosong)

| ID | Judul | Est | Depends | File disentuh | DoD (dapat dites) |
| --- | --- | --- | --- | --- | --- |
| T0.1 | Struktur repo + tooling | 0.5 | - | `controlplane/`, `tests/`, `pyproject.toml`/`requirements.txt`, `Makefile`, `.gitignore` | `python -m controlplane.cli --help` jalan; `make test` keluar 0 |
| T0.2 | CI lokal: pytest + ruff | 0.5 | T0.1 | `Makefile`, `ruff.toml` | `ruff check controlplane/ tests/` bersih pada kode kosong |
| T0.3 | AGENTS.md trio | 0.5 | T0.1 | `AGENTS.md`, `CLAUDE.md`, `.cursorrules` | perintah di AGENTS.md terbukti jalan (M0 selesai = AGENTS.md sudah benar) |

## M1 — Lapisan DB (gerbang: migrasi idempoten, CHECK teruji) `(*)`

| ID | Judul | Est | Depends | File disentuh | DoD |
| --- | --- | --- | --- | --- | --- |
| T1.1 | Koneksi + PRAGMA | 0.5 | M0 | `controlplane/db/conn.py` | WAL/busy_timeout/foreign_keys aktif; tes PRAGMA lulus |
| T1.2 | Migrasi `001_init.sql` + `cli migrate` | 1 | T1.1 | `controlplane/db/migrations/001_init.sql`, `controlplane/cli.py` | `cli migrate` dua kali idempoten (`schema_migrations` satu baris); DDL = `03-database-schema.md` §1 |
| T1.3 | Seed switches | 0.5 | T1.2 | `controlplane/db/seed.py` | 3 switch ada dengan nilai default |
| T1.4 | Tes invariants DDL | 1 | T1.2 | `tests/test_ddl_invariants.py` | pytest lulus: enum CHECK, `json_valid`, append-only trigger, invarian `valid`, gate pending unik, quarantine+reason |

## M2 — Auth + API inti (gerbang: tes auth per peran lulus) `(*)`

| ID | Judul | Est | Depends | File disentuh | DoD |
| --- | --- | --- | --- | --- | --- |
| T2.1 | CLI token create | 1 | M1 | `controlplane/cli.py`, `controlplane/api/auth.py` | token tampil sekali, tersimpan sha256; revoke kerja |
| T2.2 | Auth middleware + matriks peran | 1 | T2.1 | `controlplane/api/auth.py`, `main.py` | tes: 401 tanpa token, 403 role salah, 401 token dicabut |
| T2.3 | `/healthz` publik | 0.5 | T2.2 | `controlplane/api/routers/system.py` | respons tanpa token = status/db/orchestrator/version minimal |
| T2.4 | Targets CRUD + quarantine + requeue | 1 | T2.2 | `controlplane/api/routers/targets.py` | 409 slug duplikat; 422 slug tidak cocok; quarantine tanpa reason → 400 |
| T2.5 | Events: ingest + list (since_id) | 1 | T2.2 | `controlplane/api/routers/events.py` | event tersimpan; `since_id` cursor benar; registry event_type ditegakkan |
| T2.6 | Switches read/write | 0.5 | T2.2 | `controlplane/api/routers/control.py` | kill switch tanpa `confirm:true` → 400; nilai invalid → 422 |
| T2.7 | Runs list/stop | 0.5 | T2.2 | `controlplane/api/routers/runs.py` | stop memicu killpg; run `killed` |
| T2.8 | Usage | 0.5 | T2.2 | `controlplane/api/routers/usage.py` | agregasi window dari `usage_counters` |

## M3 — State machine + areas + gate (gerbang: semua transisi 6.1–6.4 teruji) `(*)`

| ID | Judul | Est | Depends | File disentuh | DoD |
| --- | --- | --- | --- | --- | --- |
| T3.1 | Modul state machine terpusat | 1 | M2 | `controlplane/db/state.py` | semua transisi lewat fungsi ini; ilegal → 409 + event `warn` (tes transisi ilegal) |
| T3.2 | Tes transisi 6.1–6.4 | 1 | T3.1 | `tests/test_state_machine.py` | tiap baris tabel 6.1/6.2/6.3/6.4 punya tes positif + negatif |
| T3.3 | Areas API + validasi 6.2 | 0.5 | T3.1 | `controlplane/api/routers/areas.py` | `closed` tanpa verdict → 409; `blocked` tanpa blocker_reason → 422 |
| T3.4 | Gate approvals + resolve | 1 | T3.1 | `controlplane/api/routers/gate.py` | pending duplikat → 409; resolve final; approved → queued, rejected → quarantined |
| T3.5 | Gate auto-reject 10 menit | 0.5 | T3.4 | `controlplane/orchestrator/gate_timeout.py` | gate pending > `CP_GATE_TIMEOUT_S` jadi rejected + event timeout |
| T3.6 | `gate/check` allow/hold/deny | 0.5 | T3.4 | `controlplane/api/routers/gate.py` | selalu HTTP 200; pause → hold; kill → deny |

## M4 — Orchestrator (gerbang: tes race, kill, recovery lulus) `(*)` — critical path

| ID | Judul | Est | Depends | File disentuh | DoD |
| --- | --- | --- | --- | --- | --- |
| T4.1 | Loop tick + baca switch | 0.5 | M3 | `controlplane/orchestrator/loop.py` | tick 5 dtk (`CP_TICK_S`); pause/drain/kill berhenti klaim |
| T4.2 | Klaim atomik | 1 | T4.1 | `controlplane/orchestrator/claim.py` | tes race N thread: tiap target diklaim tepat sekali |
| T4.3 | Spawn + env CP_* + prompt render | 1 | T4.2 | `controlplane/orchestrator/spawn.py`, `worker_prompt.md` | `start_new_session=True`; pgid tersimpan; prompt dirender dari DB (D-18) |
| T4.4 | Heartbeat + timeout 15 menit | 0.5 | T4.3 | `controlplane/orchestrator/liveness.py` | tanpa heartbeat > `CP_HEARTBEAT_TIMEOUT_S` → run timeout + killpg |
| T4.5 | kill_process_group | 1 | T4.3 | `controlplane/orchestrator/kill.py` | tes: worker + child + cucu, setelah kill nol proses tersisa |
| T4.6 | Breaker + exit code mapping | 0.5 | T4.5 | `controlplane/orchestrator/breaker.py` | exit 10 tanpa penalti; attempt>=max → quarantined + event breaker |
| T4.7 | Recovery startup | 1 | T4.5 | `controlplane/orchestrator/recovery.py` | run `running` dengan pgid hidup → orphaned; event `orchestrator.recovered` |
| T4.8 | Usage file → usage_counters | 0.5 | T4.3 | `controlplane/orchestrator/usage.py` | `--usage-file` terbaca sekali per cycle; event `usage.reported` |

## M5 — Findings + verifier (gerbang: tidak ada jalur ke `valid` tanpa bukti) `(*)`

| ID | Judul | Est | Depends | File disentuh | DoD |
| --- | --- | --- | --- | --- | --- |
| T5.1 | Findings ingest + redaksi rahasia | 1 | M3 | `controlplane/api/routers/findings.py`, `controlplane/api/redact.py` | ingest → draft; kredensial di payload jadi `secret_ref` + redaksi log |
| T5.2 | Status finding + invarian 6.3 | 1 | T5.1 | `controlplane/db/state.py` | `valid` tanpa proof+raw_rr → 409; `verified_at` otomatis; invalid→verifying hanya operator |
| T5.3 | Verifier replay deterministik (profil ahmed) | 1.5 | T5.2 | `controlplane/verifier/replay.py` | replay `raw_request_response` ke host `in_scope_hosts`; proof terisi; role=verifier |
| T5.4 | Gate deterministic otomatis | 1.5 | T5.3 | `controlplane/verifier/gates.py` | quarantine/novelty/ledger/credential/template/evidence-locus jalan tanpa file marker (D-17) |
| T5.5 | Hakim independen | 0.5 | T5.4 | `controlplane/verifier/judge.py` | hakim pakai model/profil terpisah dari worker (D-19); tanpa uncensored |

## M6 — WebSocket (gerbang: event tampil < 2 detik)

| ID | Judul | Est | Depends | File disentuh | DoD |
| --- | --- | --- | --- | --- | --- |
| T6.1 | `/ws` auth + hello/ping/pong | 1 | M2 | `controlplane/api/ws.py` | tanpa auth 5 dtk → tutup 4401; ping 20 dtk |
| T6.2 | Tail events + broadcast | 1 | T6.1 | `controlplane/api/ws.py` | tail `id > last_id` tiap 500 ms; DB SSOT tanpa broker |
| T6.3 | subscribe/resume/backpressure | 0.5 | T6.2 | `controlplane/api/ws.py` | resume sejak_id backlog ≤ 500; antrean > 1000 → putus |
| T6.4 | Tes WS resume + latensi | 0.5 | T6.3 | `tests/test_ws.py` | event tampil < 2 dtk; resume tidak ada event hilang |

## M7 — Frontend SPA (gerbang: alur end-to-end di browser)

| ID | Judul | Est | Depends | File disentuh | DoD |
| --- | --- | --- | --- | --- | --- |
| T7.1 | Scaffold React/Vite + serve dari `/` | 1 | M2 | `controlplane/web/` | build output disajikan `/`; CORS same-origin |
| T7.2 | Global Control Header | 1 | T7.1 | `controlplane/web/src/Header.tsx` | status orchestrator; kill switch dialog ketik KILL; pause/drain; usage |
| T7.3 | Kanban 5 kolom + WS state | 1 | T6.2, T7.1 | `controlplane/web/src/Kanban.tsx` | kartu: progress_pct, attempt n/max, badge gate; tanpa polling |
| T7.4 | Gate Modal + masking | 1 | T7.1 | `controlplane/web/src/GateModal.tsx` | form dinamis per gate_name; field sensitif di-mask |
| T7.5 | Triage Deck split view | 1 | T7.1 | `controlplane/web/src/Triage.tsx` | markdown kiri / raw rr kanan; aksi sesuai peran |
| T7.6 | Log Stream | 1 | T6.3, T7.1 | `controlplane/web/src/LogStream.tsx` | 2000 baris memori; filter severity; auto-scroll; reconnect+resume |
| T7.7 | E2E browser | 1 | T7.6 | `controlplane/web/e2e/` | alur claim→gate→resolve→complete jalan di browser |

## M8 — Hardening (gerbang: checklist keamanan lengkap, runbook ada)

| ID | Judul | Est | Depends | File disentuh | DoD |
| --- | --- | --- | --- | --- | --- |
| T8.1 | Scope wrapper validator glob | 1 | M4 | `controlplane/scope/validator.py`, `controlplane/scope/wrappers/*.py` | tool ke host luar scope ditolak + `scope.violation` + exit 20 (OQ-16) |
| T8.2 | Backup + retensi + prune | 1 | M1 | `controlplane/cli.py`, cron | backup harian 14 salinan; event 30 hari (error/critical kecuali); usage 90 hari |
| T8.3 | Unit systemd x2 | 0.5 | M4, M6 | `deploy/controlplane-api.service`, `deploy/controlplane-orchestrator.service` | Restart=on-failure; KillMode=control-group |
| T8.4 | Audit keamanan | 0.5 | T5.1 | `docs/` + `tests/test_security.py` | checklist ADD 11 lulus: hash token, role, escape UI, 0600, tanpa eval/exec |
| T8.5 | Runbook + dokumentasi akhir | 1 | T8.4 | `docs/runbook.md`, update `AGENTS.md` | runbook kill/recover/backup; laporan akhir ADD 15 selesai |

## Critical path

`T0.1 → T1.2 → T2.2 → T3.1 → T4.2 → T4.3 → T4.5 → T5.3 → T6.2 → T7.3 → T8.1` (11 task, ≈ 10.5 hari berurutan; M4/M5/M6 tumpang tindih setelah M3).

## Bukti penutup gerbang (Definition of Done repo)

- `pytest tests/ -x` lulus, termasuk tes transisi ilegal, race klaim, kill cucu, recovery, auth per peran, WS resume, invarian `valid`.
- `ruff check controlplane/ tests/` bersih.
- `docs/00-decision-log.md` diisi bila ada penyimpangan; `docs/00-open-questions.md` diperbarui bila `[OPEN]` baru muncul.
- Migrasi hanya lewat `controlplane/db/migrations/`; tanpa DDL ad-hoc runtime.
