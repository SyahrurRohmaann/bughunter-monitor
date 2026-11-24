# 00 — Decision Log

Jejak keputusan untuk Control Plane & Unified Web Dashboard. Sumber: `docs/control_plane_web_app_specification.md` (SPEC-A), `docs/Addendum v1.1 — Master Brief Generasi Dokumentasi.md` (ADD-v1.1), jawaban pengguna (Q1–Q18), dan **verifikasi lapangan ke VPS** (`ubuntu@13.251.161.33`, 2026-11-24). Bila SPEC-A dan ADD-v1.1 bertentangan, ADD-v1.1 menang (ADD-v1.1 Bagian 0), dan konfliknya dicatat di sini.

Tag: `[SPEC]` = dari SPEC-A · `[DECISION]` = keputusan ADD-v1.1/jawaban pengguna/verifikasi · `[ASSUMPTION]` = tebakan agent · `[OPEN]` = belum diketahui.

---

## V. Fakta lingkungan terverifikasi (VPS, bukan asumsi)

| # | Fakta | Bukti |
| --- | --- | --- |
| V-01 | Hermes jalan sebagai container Docker `hermes` (image `nousresearch/hermes-agent:latest`, v0.22.2), `command: gateway run`, volume host `/home/ubuntu/stacks/hermes/data` → `/opt/data` | `docker-compose.yml`, `gateway_state.json` (`code_version: 0.22.2`, `served_profiles: [default, ahmed, deni, joni, maman, riki, ujang, worker1]`) |
| V-02 | CLI Hermes = `/opt/hermes/bin/hermes` (bukan di PATH). Mode one-shot: `hermes chat -q <q> --oneshot` atau `--query-file <path>` (aman dari shell-escape), `--run-budget <sec>`, `--max-turns N`, `-t TOOLSETS`, `-s SKILLS`, `-m MODEL`, `--provider`, `--format stream-json`, `--usage-file PATH` | `hermes chat --help` (output diverifikasi di VPS) |
| V-03 | Profil `joni` nyata: `/opt/data/profiles/joni/profile.yaml` + `config.yaml` (model `Joni`, provider `openai-api`, base_url `https://9router.syahrurrohman.my.id/v1`, `max_turns: 150`, command allowlist/denylist). Profil `ahmed` dan `worker1` terdaftar di gateway | `profiles/joni/config.yaml`, `gateway_state.json` |
| V-04 | **Port 8790 sudah dipakai produksi** oleh `monitor-hub` (`monitor_hub.py`, HTTP+WS stdlib-only, token-gated, nginx → `https://agent.syahrurrohman.my.id`). SPEC-A §4 memilih 8790 → **bentrok** | `/opt/data/monitor-hub/DEPLOY_STATUS.md`, `run.sh` (`PORT=${MH_PORT:-8790}`), watchdog cron 2 menit |
| V-05 | Sistem lama = split-brain nyata: `coordination/targets.json`, `state.json`, `agent.log`, `Submission/<valid|invalid>/...` dibaca monitor-hub; DB Hermes terpisah (`state.db` 2,2 GB, `kanban.db`, `runs_idempotency.db`, `shared-state.db`) | docstring `monitor_hub.py`, listing `/opt/data` |
| V-06 | Supervisor lama = shell (`supervisor-autostart.sh`, `run.sh` pidfile+flock, `kill_stale.py`, `catch_spawner.py`, `cleanup_runsh.py`) — bukti masalah zombie/restart-loop yang SPEC-A §1.1 tuju | `scripts/supervisor-autostart.sh`, `monitor-hub/run.sh`, `kill_stale.py`, `DEPLOY_STATUS.md` § bug list |
| V-07 | Format event worker nyata: JSONL `.dash-buffer-joni.jsonl` dengan tipe `agent.heartbeat`, `finding.created` (payload: `title`, `cwe`, `evidence[]`, `target.url`, `program_id`, `task_id`, `severity`, `ts`) | pembacaan langsung isi file |
| V-08 | Spawn ledger nyata: `/opt/data/spawn-ledger.json` + `processes.json` mencatat pid/argv/purpose/spawner (contoh: `node /opt/data/profiles/joni/rea/scripts/rea.mjs mcp`, `hermes dashboard --host 0.0.0.0 --port 9119`) | pembacaan langsung isi file |
| V-09 | Aplikasi `bughunter-monitor` Next.js 15 + Drizzle + SSE sudah ada di `/opt/data/bughunter-monitor` dengan docs sendiri (`PRD.md`, `API_SPEC.md`, `ARCHITECTURE.md`, `SECURITY.md`, `FEATURES.md`) — model push + polling, DB sendiri | listing + pembacaan docs-nya |
| V-10 | Kredensial dashboard Hermes (basic-auth username/password/secret) pernah tercetak di output deploy. **Wajib dirotasi**; tidak boleh disalin ke dokumen mana pun. | `docker-compose.yml` (tercetak saat verifikasi) |
| V-11 | Hermes punya dispatcher kanban sendiri (`kanban.db`): `tasks` punya `claim_lock`, `claim_expires`, `worker_pid` + `worker_started_at` fingerprint (anti PID-recycle), `consecutive_failures` + `max_retries` (breaker), `max_runtime_seconds`, `last_heartbeat_at`, `block_kind` + `block_recurrences` (anti-loop, routed to triage), `completion_contract`, `skills`/`model_override`/`provider_override`/`reasoning_effort` per task, `idempotency_key`, `goal_mode` (judge loop). `task_runs.status` = running/done/blocked/crashed/timed_out/failed/released; outcome = completed/blocked/crashed/timed_out/spawn_failed/gave_up/reclaimed | `.schema tasks` + `.schema task_runs` |
| V-12 | Protokol event+command aplikasi Next.js: ingest batch 1–100 event, ULID idempoten, `schema_version`; tipe `approval.request` (risk, timeout_s), `command.issued/acked`; command ke agent: `pause|resume|stop|instruction|approval_decision`; agent wajib baca command tiap heartbeat ≤30 dtk, patuhi pause/stop sebelum tool call berikutnya; emergency-stop `confirm:"STOP"` + `release-lock`; approval timeout default 10 menit → reject; notifikasi Telegram throttle per aturan | `bughunter-monitor/docs/API_SPEC.md` |
| V-13 | monitor-hub produksi: rute `/api/login`, `/api/auth/status`, `/api/auth/password`, `/api/state`, `/api/cmd` (ceiling 120 dtk), `/api/targets/override`, `/api/outcomes/set`, `/api/audit`, `/api/notify/*`, `/api/submissions`; auth PBKDF2-SHA256 240k → session token TTL 12 jam; bearer token `hmac.compare_digest`; lockout 5 salah/5 menit → 429 15 menit; WS push hash-diff (idle = nol trafik) | `monitor_hub.py`, `DEPLOY_STATUS.md` |
| V-14 | Celah identitas worker: `profiles/worker1/config.yaml` = salinan persona `joni` (`agent.name: Joni`); `profiles/ahmed/config.yaml` = template generik (tanpa persona verifier); tidak ada `.dash-buffer-ahmed.jsonl`. **REVISI 2026-11-24**: klaim 'verifier belum pernah berjalan' DICABUT — ditemukan `profiles/ahmed/cache/scratch/ahmed_*/BLOCKED.md` (siklus repair/verify pernah jalan) | baca langsung config + listing + find |
| V-15 | `AGENT_INTEGRATION.md` kosong/tidak ada; tidak ada dokumen protocol worker→controller selain API_SPEC.md Next.js dan docstring monitor_hub.py | percobaan baca + listing |
| V-16 | Alur worker legacy terverifikasi di `/tmp/o1_ab/scripts_post/` (workspace audit sesi agent lain, bukan jalur produksi): `prevalid_gate.py` 3275 baris definisikan G1–G11 (baris 21-45); `reconcile_reports.py:93-105` replika verbatim `GATE_LIST`; `promote_report.sh` rc=0 promote, rc=1 FAIL tinggal staging + `BLOCKED.md`, rc=2 gate tak jalan; `worker_dispatch.sh` 2685 baris (staging → promote → `reconcile/NEED_WORK`); `worker2_daemon.sh` trigger 10 dtk + sweep 120 dtk; `supervisor.sh` ~1463 spawn `worker_dispatch.sh`; model repair `rv/deepseek-ai/DeepSeek-V4.1-Flash-1017` vs verify `ag/gemini-3.8-flash-high` + fallback berjenjang | sed/grep langsung dalam container |
| V-17 | Koordinasi nyata di `profiles/<nama>/cache/scratch/coordination/handoffs` (joni + maman); `PROTOCOL.md` tidak ada di `/opt/data` maupun `/tmp/o1_ab` — format handoff de facto, bukan dokumen resmi | find + ls |

## D. Konflik SPEC-A vs ADD-v1.1 (ADD-v1.1 menang)

| # | Konflik | SPEC-A | ADD-v1.1 | Keputusan final |
| --- | --- | --- | --- | --- |
| D-01 | Isolasi proses saat spawn | `preexec_fn=os.setpgrp` | `start_new_session=True` (setsid) | `subprocess.Popen(..., start_new_session=True)`. `preexec_fn` tidak aman pada proses multi-thread; setsid memberi isolasi process group setara sehingga `os.killpg(pgid)` tetap berlaku. `[DECISION]` |
| D-02 | Siklus berakhir karena gate | SPEC-A 3.3 menghitung semua siklus非-0 sebagai kegagalan | Exit code 10 (gate dibuat) tidak dihitung kegagalan | Exit 10 = `blocked` tanpa penalti `attempt_count`. `[DECISION]` |
| D-03 | Endpoint resolve approval | SPEC-A 4.1 hanya `GET/POST /api/gate/approvals`, tanpa resolve | ADD-v1.1 8.2 menambah `POST /api/gate/approvals/{id}/resolve` | Endpoint `resolve` ditambahkan. `[DECISION]` |
| D-04 | Endpoint di luar daftar SPEC-A | SPEC-A 4.1 hanya 10 endpoint | ADD-v1.1 8.2 menambah detail target, areas, runs, events, switches, usage, PATCH targets, PATCH areas, PATCH findings status, requeue | Semua endpoint ADD-v1.1 8.2 dipakai; daftar lengkap di `docs/04-api-spec.md`. `[DECISION]` |
| D-05 | Verifier | SPEC-A menyebut "Verifier Tree (Ahmed)" tanpa definisi | ADD-v1.1 7.7 default replay deterministik | Verifier = proses terpisah (`role='verifier'` di `worker_runs`), di-spawn orchestrator saat finding `verifying`; replay `raw_request_response` ke host di `in_scope_hosts`, lalu isi `verification_proof`. Profil Hermes `ahmed` (V-03) dipakai sebagai runtime verifier. `[DECISION]` |
| D-06 | Siapa isi `target_areas` | tidak dijelaskan di SPEC-A | Worker saat discovery lewat `POST /api/targets/{id}/areas` | Worker mengisi area lewat API. `[DECISION]` (Q4) |
| D-07 | Frontend SPA | SPEC-A 5: SPA tanpa menyebut stack | ADD-v1.1 default tanpa build step | Pengguna pilih **React/Vite** (Q1). Penyimpangan dari default dicatat. `[DECISION]` |
| D-08 | Port API | SPEC-A §4: port `8790` | ADD-v1.1 tidak membahas | **8790 sudah dipakai monitor-hub produksi (V-04).** CP API bind `127.0.0.1:8791` (`CP_PORT=8791`). SPEC-A 8790 dinyatakan keliru; catat di sini. `[DECISION]` |
| D-09 | Hubungan dengan aplikasi Next.js `bughunter-monitor` yang sudah jalan (V-09) | tidak disebut | tidak disebut | CP (FastAPI + SQLite WAL + orchestrator) jadi **satu-satunya penulis状态**; Next.js lama masuk mode *frozen/read-only* selama migrasi, lalu frontend-nya diganti SPA React/Vite CP (Q1). Dua penulis DB = split-brain, akar masalah V-05. `[DECISION]` |
| D-10 | Kontrak worker Hermes | SPEC-A tidak menyebut | ADD-v1.1 7.2 `[OPEN: Q3]` | Tertutup sebagian dari V-02: spawn = `/opt/hermes/bin/hermes chat --query-file <CP prompt file> --oneshot --run-budget <sec> --format stream-json --usage-file <tmp> -m <model> -s <skills>` + env `CP_*`. Isi prompt awal = CP yang miliki file-nya (`controlplane/orchestrator/worker_prompt.md`), bukan milik Hermes. Sisa `[OPEN]` = isi prompt & skill set; lihat `00-open-questions.md`. `[DECISION]` + `[OPEN]` |
| D-11 | Sumber usage/token | Q7 default laporan event | V-02 menunjukkan `--usage-file` | Worker tulis usage ke file, orchestrator membaca sekali per cycle dan menulis `usage_counters` + event `usage.reported`. Lebih hemat daripada parse log. `[DECISION]` |
| D-12 | Semantics orchestrator | SPEC-A/addendum desain baru | Hermes `kanban.db` sudah membuktikan semantics ini di produksi (V-11) | CP **mengadopsi** semantics yang sudah terbukti ke `control.db`: claim lock + expiry, fingerprint worker (pid + start-time) untuk kill aman anti PID-recycle, breaker `consecutive_failures`, `block_kind` + recurrence limit, `completion_contract`, override per-run (`skills`, model, provider, reasoning). Kolom-kolom ini masuk desain `worker_runs`/`targets` turunan tanpa menyalin tabel kanban. `[DECISION]` |
| D-13 | Taxonomy event | ADD-v1.1 8.4 registry 15 tipe | BM Next.js punya taxonomy matang (V-12) | Registry CP = ADD-v1.1 8.4 + adopsi bermakna: `approval.request` → gate dibuat (`gate.blocked`), `command.issued`/`command.acked` → channel WS `state` (bukan polling), `coverage.update` → progres `target_areas`, `asset.discovered` → discovery area, `usage` → `usage.reported`, `agent.loop_suspected` → deteksi ulang via `last_attempt_at`+heartbeat. Jenis baru wajib masuk registry. `[DECISION]` |
| D-14 | Channel command ke worker | ADD-v1.1 tidak menjelaskan cari worker menerima perintah | BM pakai polling `GET /agents/:id/commands` tiap heartbeat | CP: **push lewat WS `state`** bila worker terhubung; bila tidak, worker baca `GET /api/gate/check/{target_id}` saat heartbeat (sudah ada di ADD 8.2) — decision/kill switch tersamaratakan di satu endpoint. Ack = event `command.acked`. Lebih hemat dari polling BM. `[DECISION]` |
| D-15 | Timeout approval gate | ADD-v1.1 tidak menyebut | BM: 10 menit → reject | Gate pending auto-reject setelah 10 menit (`gate_timeout_s` configurable via env, F-10); event `gate.resolved` dengan alasan timeout. `[DECISION]` |
| D-16 | Hubungan CP dengan `kanban.db` Hermes | tidak disebut | kanban.db milik gateway Hermes untuk keperluan lain | CP **tidak menulis** `kanban.db`; `control.db` tetap SSOT untuk pipeline audit. Kanban Hermes bebas jalan untuk keperluan non-audit. Menulis dua DB = split-brain baru (V-05). `[DECISION]` |
| D-17 | Desain gate CP | SPEC-A gate human-only | V-16: legacy punya 11 gate deterministic + hakim LLM terpisah dari repair | CP: gate deterministic otomatis (quarantine/novelty/ledger/credential/template/evidence-locus) di layer verifier + state machine; `valid` tetap butuh `verification_proof` + `raw_request_response` (aturan keras #4); hakim independen = model/profil terpisah dari worker (D-10). File marker `BLOCKED.md`/`NEED_WORK` tidak dipakai — diganti event `gate.blocked` + row `gate_approvals` (aturan keras #1) `[DECISION]` |
| D-18 | Channel koordinasi worker | Legacy pakai file + log di `cache/scratch/coordination` | V-17 | CP: semua koordinasi lewat DB + WS; `worker_prompt.md` dirender dari DB, bukan file marker `[DECISION]` |
| D-19 | Kebijakan model | Pengguna: jangan pakai model uncensored; ambil seperlunya dari daftar 9router | Daftar model 2026-11-24 | DILARANG: `deepseek-v4-flash-uncensored`, `DeepSeekUncen`, `Deepseekcenb`, `NoctaUncenZero100`, `DeepSeekUncenEsca`, `DeepSeekHV1Unce`, `dsuNCENNEW1`, `NoctaDeepSeekZR*`, `NoctaGpt*`, `NoctaGLM*`, `ProbeV*`. Terpakai: worker repair `deepseek-v4.1-flash` (Regular), verifier hakim `gemini-3.8-flash-high` (Regular), subagent dokumen `claude-sonnet-5.5`/`claude-haiku-5.5`, kode `kimi-k2.7-code`. Catatan: tool `task()` tidak menerima parameter model; kebijakan mengikat routing model CP (worker/verifier) + referensi pemilihan tier. Subagent model diatur harness, bukan dokumen ini `[DECISION]` |
| D-20 | Multi-platform bug bounty | Pengguna: "bisa banyak platform, seperti independent, bugcrowd, yeswehack, hackerone dll" | `CHECK` platform 4 nilai | `targets.platform` diperluas jadi 7 nilai: `hackerone`, `bugcrowd`, `yeswehack`, `intigriti`, `vdp`, `independent`, `internal`. Penambahan platform baru hanya via migrasi bernomor (aturan keras #7); `002_add_platforms.sql` rebuild tabel `targets` karena SQLite tidak dapat mengubah `CHECK` via `ALTER TABLE`. Platform = asal program, bukan multi-tenant (ADD 3). `[DECISION]` |
| D-21 | Template prompt worker | Sumber tunggal warisan = heredoc `scripts/worker_dispatch.sh:404-405` (sistem lama); render per target via substitusi Python (`:1717`) + guard placeholder tersisa (`:1732`); eksekusi `hermes -p worker1 chat --query-file "$PROMPT_FILE" --oneshot` (`:1882`) | OQ-1; D-10; D-18 | CP mengadopsi mekanisme yang sama: `controlplane/orchestrator/worker_prompt.md` jadi sumber tunggal template, placeholder `{target}`, `{scope}`, `{areas}` disubstitusi dari DB, dispatch berhenti bila ada placeholder tersisa. Isi template warisan + skill set (`-s`) per jenis target belum disalin ke repo CP `[OPEN: OQ-1]` |

## E. Keputusan dari jawaban pengguna (Bagian 12 ADD-v1.1)

| Q | Pri | Jawaban | Dampak dokumen |
| --- | --- | --- | --- |
| Q1 | 🟡 | React/Vite | `02-technical-design.md` § frontend, `06-implementation-plan.md` M7 |
| Q2 | 🟡 | `MAX_WORKERS=2` | Slot klaim = 2 (`CP_MAX_WORKERS`) |
| Q3 | 🔴 | Ditutup dari verifikasi VPS (D-10); sisa isi prompt = OQ-1 | M4 dapat jalan dengan placeholder prompt CP |
| Q4 | 🔴 | Worker isi `target_areas` via `POST /api/targets/{id}/areas` | State machine 6.2, API areas |
| Q5 | 🔴 | Satu operator, bind `127.0.0.1` + reverse proxy TLS | Auth, CORS same-origin, threat model |
| Q6 | 🔴 | Verifier = replay deterministik (ADD-v1.1 7.7), runtime profil `ahmed` | `worker_runs.role='verifier'`, invarian finding `valid` |
| Q7 | 🟡 | Usage dari laporan worker | `usage_counters`; diperkuat `--usage-file` (D-11) |
| Q8 | 🟡 | Kredensial gate sebagai `secret_ref` ke file `0600` di luar DB | Masking di UI/log; `context_data`/`resolution_data` tak pernah simpan kredensial mentah |
| Q9 | 🟡 | `completed` dilarang bila ada area `blocked` | State machine 6.2, validasi PATCH areas |
| Q10 | 🟡 | Gate `rejected` → target `quarantined` | State machine 6.1 |
| Q11 | 🟡 | `submitted` = penanda manual | Findings API; tanpa integrasi platform bounty di MVP |
| Q12 | 🟡 | Retensi per ADD-v1.1 Bagian 5 | events 30 hari (kecuali `severity >= error`), usage 90 hari, backup harian 14 salinan |
| Q13 | 🟡 | systemd, SQLite >= 3.35 | Deployment; `RETURNING` butuh >= 3.35 (V-01 host SQLite 3.45.1 memenuhi) |
| Q14 | 🟡 | Skala per ADD-v1.1 Bagian 11 | 1 operator, <= 500 target, <= 100 ribu event/hari |
| Q15 | 🟡 | Prosa Indonesia, identifier Inggris | Semua dokumen |
| Q16 | 🔴 | Wrapper tool + validator scope glob | `controlplane/scope/`, exit 20 untuk pelanggaran |
| Q17 | 🟡 | 1 developer + AI agent | Estimasi `06-implementation-plan.md` |
| Q18 | 🟡 | Kontrak exit code 0/10/20/30 dapat diimplementasikan di Hermes | Kontrak worker 7.2 final |

## F. Keputusan teknis turunan

| # | Keputusan | Status |
| --- | --- | --- |
| F-01 | Dua proses terpisah: `controlplane-api` dan `controlplane-orchestrator`, berbagi `control.db` (SQLite WAL, `busy_timeout=5000`) | `[DECISION]` ADD-v1.1 Bagian 4 |
| F-02 | Write DB multi-statement pakai `BEGIN IMMEDIATE`; transaksi pendek; tidak ada transaksi terbuka melewati `await`/jaringan | `[DECISION]` |
| F-03 | FK: `gate_approvals.target_id` → `ON DELETE CASCADE`; `findings.area_id` → `ON DELETE RESTRICT` | `[DECISION]` |
| F-04 | Semua kolom enum pakai `CHECK`; kolom JSON pakai `CHECK (json_valid(...))` | `[DECISION]` ADD-v1.1 Bagian 5 |
| F-05 | Broadcast WS: proses API men-tail `pipeline_events` tiap 500 ms; tanpa message broker; DB tetap SSOT | `[DECISION]` ADD-v1.1 Bagian 9 |
| F-06 | Auth: Bearer token, hash sha256 di `api_tokens`, CLI `python -m controlplane.cli token create`; `/healthz` publik minimal tanpa token | `[SPEC]`/`[DECISION]` |
| F-07 | Kredensial gate: `secret_ref` ke file di luar DB, izin `0600`; masking otomatis di UI dan log | `[DECISION]` (Q8) |
| F-08 | Deployment: dua unit systemd `controlplane-api` + `controlplane-orchestrator`, `Restart=on-failure`, `KillMode=control-group` | `[DECISION]` (Q13) |
| F-09 | **Keamanan diadopsi dari `bughunter-monitor/docs/SECURITY.md` (V-09)**: redaksi otomatis (`Authorization`, `Cookie`, `Set-Cookie`, pola JWT/AKIA/ghp_/sk-/private key) saat ingest event & finding, sebelum simpan dan sebelum kirim notifikasi; audit append-only via trigger DB; scope guard dua lapis (wrapper validator + egress allowlist sebagai lapisan kedua yang tidak bergantung agent) | `[DECISION]` peningkatan dari SPEC-A |
| F-10 | **Controller flexible**: seluruh perilaku via env (`CP_*`) + `runtime_switches` tanpa restart; jenis gate baru didaftarkan di tabel + registry kode, bukan hardcode; `event_type` extensible lewat registry (ADD-v1.1 8.4) | `[DECISION]` permintaan pengguna |
| F-11 | **Efisiensi**: anti-starvation via `last_attempt_at` (ADD-v1.1 6.1); WS push bukan polling; heartbeat 60 s; tick 5 s; tail WS 500 ms; `usage_counters` dari `--usage-file` bukan parse log | `[DECISION]` |
| F-12 | **Breaker exit-0 gate (T4.6, ADD 7.2)**: `apply_exit` memperlakukan exit 0 sebagai `completed` hanya bila ≥1 area dan semuanya `closed`; exit 0 lain = siklus gagal (PRD ADD 6.1). Attempt dihitung `attempt_count+1` sekali lalu dipakai di cabang penalty & quarantine (sebelumnya: cek `attempt` tapi tulis tanpa +1 → trip mustahil). Quarantine wajib `quarantine_reason` otomatis `"breaker: attempt N/M (run …)"` (aturan keras #4/CHECK DB). `sweep_exits` idempoten via marker `end_reason='swept'` (sebelumnya: sweep ulang tiap tick → `TransitionError blocked→blocked`) | `[DECISION]` implementasi M4, dibuktikan tes `test_m4_orchestrator.py` |
| F-13 | **RoleError handler (T3.x, 04-api-spec §1)**: `require_role` menaikkan `RoleError` tanpa handler → role salah jadi HTTP 500; spesifikasi janji 403. Ditambah handler di `api/main.py`: 401 `unauthorized` / 403 `forbidden` | `[DECISION]` bug produk ditemukan lewat tes |
| F-14 | **Commit discipline events API (T2.5)**: `ingest_event` tidak pernah `con.commit()` → WRITE lock ditahan tanpa batas, POST berikutnya kena `database is locked`. Diperbaiki: commit setelah INSERT (sesuai F-02) | `[DECISION]` bug produk ditemukan lewat tes |
| F-15 | **Identitas worker vs profil Hermes (OQ-4)**: satu profil per peran — `worker1` untuk worker, `ahmed` untuk verifier. Identitas audit memakai env `CP_AGENT_ID`, bukan nama profil; nama profil hanya diteruskan ke perintah Hermes dan tidak pernah masuk `worker_runs`/`agent_id`. Override via `CP_WORKER_PROFILE` / `CP_VERIFIER_PROFILE` | `[DECISION]` pengguna 2026-11-24, menutup OQ-4 |
| F-16 | **Bypass auth untuk shell SPA**: middleware HTTP di `api/main.py` mengembalikan 401 untuk semua path kecuali `/healthz`. Agar SPA bisa dimuat tanpa token (T7.1) tanpa membuka API, bypass diperluas ke path non-API (`/`, aset statis, fallback SPA). **`/api/*` tetap sepenuhnya terautentikasi** — bypass hanya untuk shell UI, bukan data. Token tetap wajib untuk setiap panggilan API dari browser dan untuk `/ws` | `[DECISION]` orkestrasi M7 2026-11-24 |
| F-17 | **Penyimpangan implementasi M4 proses (T4.3/T4.5/T4.7/T4.8)**: (a) argumen profil Hermes memakai flag global `-p <profil>` **sebelum** subcommand `chat` (`hermes -p worker1 chat …`), sesuai bentuk yang terbukti di sistem lama (D-21), bukan `… chat … -p <profil>`; (b) `start_new_session=True` dipaksakan setelah `popen_kwargs` diterapkan, sehingga pemanggil tidak dapat mematikan isolasi process group (aturan keras #2); (c) `kill_process_group` menolak `pgid <= 0` dengan `reason='invalid-pgid'` karena `os.killpg(0, sig)` berarti "grup milik pemanggil sendiri" — bukan sasaran kill run; (d) recovery menutup SEMUA `worker_runs` berstatus `running` sebagai `orphaned` (bukan hanya yang pgid-nya hidup), karena run hantu tanpa pgid hidup akan menahan slot `CP_MAX_WORKERS` selamanya; (e) usage file JSONL dideteksi dengan mencoba parse seluruh teks sebagai JSON lebih dulu lalu jatuh ke per-baris, sebab JSONL objek selalu diawali `{` sehingga deteksi prefiks keliru; (f) `guard start_new_session` dan `popen_kwargs` diuji lewat probe yang menggantikan modul `subprocess` di `spawn.py` | `[DECISION]` implementasi M4 2026-11-24, dibuktikan `tests/test_m4_process.py` (Windows + WSL POSIX) |

## G. Asumsi agent (`[ASSUMPTION]`, boleh diubah pengguna)

- A-01: Struktur direktori `controlplane/` per ADD-v1.1 Bagian 11, di dalam repo ini (`D:\Project Web\bughunter-monitor`), bukan di `/opt/data/scripts/`.
- A-02: Retensi per ADD-v1.1 Bagian 5 (30/90 hari, backup 14 salinan) — dikonfirmasi Q12.
- A-03: Perintah build/test/run di `AGENTS.md` mengacu pada keadaan **setelah M0** (scaffold ada); sebelum M0 perintah belum terbukti.
- A-04: Skala awal per Q14.
- A-05: CP berjalan **di dalam container `hermes`** (volume `/opt/data` sama dengan host `/home/ubuntu/stacks/hermes/data`), sehingga `CP_DB_PATH=/opt/data/control/control.db` dan `/opt/hermes/bin/hermes` tersedia. Alternatif container terpisah = pekerjaan tambahan tanpa manfaat saat ini.

## H. Penyimpangan dari default ADD-v1.1

- H-01: Stack frontend React/Vite (default ADD-v1.1 = tanpa build step). Dampak: ada langkah build di M7; SPA disajikan dari `/` oleh backend lewat build output.
- H-02: `MAX_WORKERS=2` (default 1).
- H-03: Port API 8791, bukan 8790 (D-08).
- H-04: Aplikasi Next.js eksisting dibekukan (frozen) selama migrasi, bukan dikembangkan paralel (D-09).

## I. Tindakan keamanan mendesak (bukan bagian dokumen, tapi tercatat)

- I-01: Rotasi `HERMES_DASHBOARD_BASIC_AUTH_PASSWORD` dan `..._SECRET` di `docker-compose.yml` — nilainya pernah tercetak di sesi ini (V-10). `[DECISION]` wajib, sebelum M8 selesai.
- I-02: `.env`, `.token`, `.password`, `auth.json`, `*_keys.*` di VPS tidak boleh dibaca/dicopy ke repo atau dokumen. Verifikasi selanjutnya hanya boleh mengambil nama kunci, bukan nilai.
