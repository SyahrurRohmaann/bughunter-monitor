# 02 — Technical Design (Agent Runtime)

**Sistem:** Control plane pipeline audit keamanan otonom. **Pendamping:** `01-PRD.md`, `00-decision-log.md`, `03-database-schema.md`, `04-api-spec.md`, `06-implementation-plan.md`. **Bahasa:** prosa Indonesia, identifier Inggris. Tag: `[SPEC]` = SPEC-A/ADD-v1.1, `[DECISION]` = decision log, `[ASSUMPTION]` = default yang bisa diubah, `[OPEN]` = tercatat di `00-open-questions.md`.

> **Pivot 2026-11-25 `[DECISION F-18]`**: engine eksekusi LLM adalah **agent loop milik CP sendiri** (`controlplane/agent/`) yang memanggil API OpenAI-compatible (`POST {base_url}/chat/completions`) dengan tool calling. Runtime LLM pihak ketiga (`hermes chat`, profil `-p`, `--query-file`) **dihapus total** dari rancangan — tidak ada komponen aktif yang memakainya. Workflow bisnis (targets → areas → findings → gate → verifier → kanban) tidak berubah; hanya mesin eksekusinya.

---

## 1. Prinsip Arsitektur

- **SSOT**: satu SQLite WAL `control.db` (`CP_DB_PATH`). Tidak ada status di file flat, tidak ada penulis kedua (aturan keras #1, #7).
- **Dua proses CP**: `controlplane-api` (FastAPI, ASGI, `127.0.0.1:8791`) + `controlplane-orchestrator` (daemon Python) berbagi DB. **Proses ketiga jenis**: worker/verifier run, yaitu `python -m controlplane.agent.loop`, di-spawn per run oleh orchestrator dan diisolasi per process group.
- **Akses DB**: `sqlite3` stdlib; SQL manual, tanpa ORM berat `[ASSUMPTION]`.
- **Konkurensi SQLite**: transaksi pendek; `BEGIN IMMEDIATE` untuk write multi-statement; `busy_timeout=5000`; tidak ada transaksi terbuka melewati `await`/panggilan jaringan (penting: agent loop melakukan panggilan HTTP LLM — koneksi DB harus ditutup sebelum panggilan itu).
- **Waktu** UTC ISO-8601 `Z`; **ID**: UUID v4 untuk findings/approvals/runs, slug untuk targets.
- **Spawn**: `subprocess.Popen(..., start_new_session=True)`; mati lewat `os.killpg(pgid, ...)` (aturan keras #2) — tidak berubah dari desain lama.
- **Bahasa backend**: Python 3.12 + FastAPI; tidak ada rewrite ke Rust/Go `[DECISION F-18]`.
- **Frontend**: SPA React/Vite disajikan dari `/` (D-07), dengan tambahan panel kontrol provider/model/worker.

## 2. Diagram Komponen

```mermaid
flowchart LR
  OP[operator / reviewer / viewer browser] -->|HTTPS via reverse proxy TLS| SPA[SPA React/Vite dari /]
  SPA -->|REST + WS /ws| API[controlplane-api FastAPI 127.0.0.1:8791]
  API --> DB[(control.db SQLite WAL)]

  ORC[controlplane-orchestrator daemon] -->|claim atomik, transitions, breaker, killpg| DB
  ORC -->|spawn start_new_session=True, env CP_*| LOOP[python -m controlplane.agent.loop --run-id ID]

  LOOP --> CLIENT[agent/client.py<br/>OpenAI-compatible]
  LOOP --> REG[agent/tools.py<br/>tool registry]
  LOOP --> TXT[agent/prompt.py<br/>system + task prompt]

  CLIENT -->|POST base_url + /chat/completions<br/>Authorization: Bearer dari file 0600| LLM[provider eksternal / 9router]
  REG -->|wajib: scope check| SCV[scope/validator.py<br/>glob vs in_scope_hosts]
  SCV -->|in-scope| BIN[binari di /usr/local/bin<br/>nuclei katana httpx naabu bbot]
  SCV -->|di luar scope: tolak, exit 20| NONE[tidak ada trafik keluar]

  LOOP -->|agent_messages, tool_invocations, heartbeats| API
  VF[verifier run: loop dgn role=verifier] --> CLIENT
  API -->|tail pipeline_events tiap 500ms| WS[WS broadcast /ws]
  CLI[controlplane.cli token migrate backup prune] --> DB
```

Tiga hal yang **wajib** terlihat di diagram: (a) orchestrator tidak pernah memanggil provider LLM sendiri; (b) setiap tool lewat `scope/validator.py` dulu; (c) API key hanya dibaca dari file `0600` oleh `agent/client.py`, tidak melalui API/DB.

## 3. Agent Runtime

### 3.1 Struktur paket `controlplane/agent/`

| File | Tanggung jawab |
| --- | --- |
| `loop.py` | Entry point `python -m controlplane.agent.loop --run-id <uuid>`. Memuat snapshot konfigurasi run, membangun prompt, menjalankan siklus LLM↔tool, menulis transkrip, mengakhiri dengan exit code kontrak §7. |
| `client.py` | Klien HTTP OpenAI-compatible: `POST {base_url}/chat/completions`, `GET {base_url}/models`. Membaca API key dari `api_key_ref` (file `0600`) di memori, tidak pernah menulisnya ke log/DB. Menangani timeout, retry terbatas, dan pembacaan `choices[].message.tool_calls`. |
| `tools.py` | Registry tool: nama, JSON Schema argumen, handler, dan flag `requires_scope`. Satu-satunya jalan untuk menambah tool baru (enum `tool_invocations.tool_name` + migrasi). |
| `prompt.py` | System prompt tetap (aturan keras + format jawaban) + task prompt yang dirender dari DB (target, scope, area, gate history) — sumber tunggal template; guard "placeholder tersisa" menggantikan mekanisme dispatch lama, lihat §3.5. |

### 3.2 Loop (pseudocode kontrak)

```
snapshot = load_run(run_id)            # provider_id, model_id, base_url, api_mode, max_steps, temperature
messages = [system_prompt(), task_prompt(snapshot)]
for step in range(snapshot.max_steps):
    if kill/pause requested: exit per §7
    heartbeat_if_due()
    resp = client.chat(messages, tools=registry.schemas())      # event: model.request / model.response
    persist_message(seq++, role="assistant", content, tool_calls)
    if not resp.tool_calls:
        exit 0 (finish) atau 30 bila model berhenti tanpa tool yang valid
    for call in resp.tool_calls:
        tool = registry.get(call.name)                           # tak dikenal -> hasil error, bukan exit
        if tool.requires_scope and not validator.allows(call.args, snapshot.in_scope_hosts):
            event scope.violation (error); tool_invocations(in_scope=0, exit_code=NULL)
            exit 20                                              # tool TIDAK dijalankan
        result = execute(tool, call.args)                        # event: tool.result
        persist_message(seq++, role="tool", tool_call_id=call.id, content=result.excerpt)
        persist_tool_invocation(...)
        if tool is finish / request_gate: exit sesuai §7
exit 30 (budget/max_steps habis)
```

Setiap iterasi menghasilkan tepat satu baris `agent_messages` `assistant` + satu baris `tool` per `tool_call`, dengan `seq` monoton per run (`UNIQUE(run_id, seq)`).

### 3.3 Alur data konfigurasi (snapshot saat spawn)

1. `PATCH /api/settings/roles/{role}` menulis `role_settings`.
2. Orchestrator saat claim memilih role yang relevan (`worker`; atau `verifier`/`judge` saat verifikasi) dari `role_settings` dan **menyalin** `provider_id`, `model_id`, serta `agent_config` (JSON: `base_url`, `api_mode`, `temperature`, `max_steps`, `prompt_version`, `mode`) ke `worker_runs`. `worker_runs.role` tetap `worker`|`verifier`; mode `judge` direkam di `agent_config.mode` (F-21).
3. `agent/loop.py` membaca `worker_runs` + `model_providers` (untuk `api_key_ref`), bukan `role_settings`.
4. Konsekuensi: perubahan provider/model di dashboard berlaku untuk run berikutnya; run aktif tetap memakai snapshot-nya. Ini menjawab "kontrol penuh tanpa mengacaukan run berjalan".

`agent_config` **tidak** memuat `api_key_ref` — path rahasia dibaca dari `model_providers` saat run mulai, sehingga rotasi key berlaku di run berikutnya juga.

### 3.4 Kontrak provider & model

- Provider = baris `model_providers`: `name, base_url, api_key_ref, api_mode, enabled`.
- `api_mode` default `chat_completions`. Nilai `responses` dicatat sebagai opsi masa depan (API `/responses` bergaya Codex) tetapi **bukan** default dan boleh belum diimplementasikan.
- API key: diterima **sekali** oleh `POST /api/providers` (atau `PATCH`), ditulis API ke `CP_SECRETS_DIR/provider-<id>.key` dengan `chmod 0600`, lalu hanya path-nya (`api_key_ref`) yang disimpan. Key tidak pernah dikembalikan di respons, tidak masuk `pipeline_events`, tidak masuk log (redaksi otomatis).
- Katalog: `POST /api/providers/{id}/test` melakukan `GET {base_url}/models` lalu menulis `model_catalog` (`provider_id, model_id, context_length, fetched_at`).
- Pemilihan per peran: `role_settings` (`role ∈ worker|verifier|judge|triage`).
- Snapshot: `worker_runs.provider_id/model_id/agent_config` (§3.3).

### 3.5 Prompt

`prompt.py` membangun dua lapis:

- **System prompt** (statis, versi `prompt_version`): aturan keras (#5 scope, #6 rahasia), kontrak tool, format laporan finding, larangan mengeksekusi perintah shell bebas.
- **Task prompt** (render dari DB): target, `in_scope_hosts`, area dengan `bug_classes`, riwayat gate, sisa budget. Placeholder yang tidak tersubstitusi → run gagal **sebelum** LLM dipanggil (guard yang sama dengan desain lama, kini di `prompt.py`).

Prompt adalah dokumen kerja, bukan rahasia; `prompt_version` disimpan di `agent_config` agar transkrip bisa ditelusuri ke versi prompt.

## 4. Tool Agent

Registry di `controlplane/agent/tools.py`. Semua argumen divalidasi JSON Schema sebelum eksekusi. `scope check = wajib` berarti `scope/validator.py` mencocokkan target host terhadap `in_scope_hosts` **sebelum** proses anak dijalankan.

| Tool | Argumen (ringkas) | Fungsi | Scope check |
| --- | --- | --- | --- |
| `run_tool` | `{tool: nuclei\|katana\|httpx\|naabu\|bbot, target_host, args: string[], timeout_s?}` | menjalankan binary toolchain dengan argumen terstruktur (bukan shell) | **wajib** — `target_host` harus in-scope |
| `http_request` | `{method, url, headers?, body?, timeout_s?}` | kirim satu HTTP request (replay/verifikasi) | **wajib** — host dari `url` harus in-scope |
| `list_areas` | `{}` | baca area target dari API CP | tidak |
| `report_area` | `{area_id, status, verdict?, blocker_reason?}` | update area lewat API CP (state machine 4.2) | tidak |
| `report_finding` | `{title, bug_class, severity, area_id?, poc_markdown, raw_request_response?}` | ingest finding lewat API CP (status `draft`) | tidak |
| `request_gate` | `{gate_name, required_action, context_data?}` | buat gate lalu hentikan run (exit 10) | tidak |
| `heartbeat` | `{}` | kirim heartbeat + baca keputusan pause/stop | tidak |
| `finish` | `{summary, areas_status[]}` | tutup run dengan ringkasan (exit 0) | tidak |

Aturan eksekusi:

- `run_tool` memakai `argv` list (tanpa `shell=True`); hanya binary dari allowlist di `/usr/local/bin`. Argumen yang memuat URL/host di-ekstraksi dan divalidasi juga (nuclei/katana menerima `-u`, `-list`).
- Tool yang melanggar scope → `scope.violation` (severity `error`) + **exit 20**, dan `tool_invocations` mencatat `in_scope=0, exit_code=NULL` (bukti DB bahwa tool tidak jalan — `03` §4).
- Output tool dipotong 8 KiB dan diredaksi sebelum masuk `agent_messages.content` / `tool_invocations.output_excerpt`.
- `report_*`/`request_gate` memakai token worker (`CP_WORKER_TOKEN`) ke API CP; agent tidak pernah menulis DB langsung (satu penulis logis: API + orchestrator).

## 5. Diagram Sequence

### 5.1 Claim → spawn agent loop

```mermaid
sequenceDiagram
  participant O as orchestrator
  participant DB as control.db
  participant L as agent.loop (process group baru)

  O->>DB: BEGIN IMMEDIATE; claim target queued -> active (RETURNING *); COMMIT
  O->>DB: baca role_settings[worker] + model_providers
  O->>DB: INSERT worker_runs(status=running, provider_id, model_id, agent_config)
  O->>L: Popen([python, -m, controlplane.agent.loop, --run-id, ID], start_new_session=True, env CP_*)
  L->>DB: UPDATE worker_runs SET pid, pgid
  O->>DB: event task.started
```

### 5.2 Siklus agent (satu step)

```mermaid
sequenceDiagram
  participant L as agent.loop
  participant A as controlplane-api
  participant P as provider LLM
  participant S as scope/validator
  participant T as toolchain host

  L->>P: POST {base_url}/chat/completions (messages + tools, Bearer key dari file 0600)
  P-->>L: assistant message (+ tool_calls)
  L->>A: POST /api/telemetry/event model.response
  loop tiap tool_call
    alt butuh scope
      L->>S: validasi target_host vs in_scope_hosts
      alt di luar scope
        L->>A: event scope.violation (error)
        L-->>L: exit 20, tool tidak dijalankan
      else in-scope
        L->>T: exec argv (nuclei/katana/...)
        T-->>L: stdout/stderr (dipotong 8 KiB, diredaksi)
      end
    end
    L->>A: POST /api/telemetry/event tool.result
    L->>A: tulis transkrip (agent_messages + tool_invocations)
  end
  L->>P: lanjut step berikutnya (messages + hasil tool)
```

Catatan: penulisan `agent_messages`/`tool_invocations` dilakukan API (agent memanggil endpoint internal) **atau** langsung ke DB oleh `loop.py` dengan `BEGIN IMMEDIATE` pendek. Pilihan final = menulis langsung dari loop (transkrip intensif, hindari beban API), dengan syarat koneksi ditutup sebelum panggilan LLM. `[ASSUMPTION F-20]`.

### 5.3 Gate & kill (tidak berubah)

Gate: worker `POST /api/gate/approvals` → target `blocked` → exit 10 tanpa penalti; operator resolve; auto-reject 10 menit (D-15).
Kill: operator `POST /api/control/switch {kill_switch_active:1, confirm:true}` → orchestrator `os.killpg(pgid, SIGTERM)` → grace 5 dtk → SIGKILL → reap; target `active` → `queued` tanpa penalti; event `worker.killed`.
Stop per run: `POST /api/runs/{id}/stop` → `os.killpg` → run `killed` dengan `end_reason='operator_stop'`.

### 5.4 Recovery

Orchestrator start → semua `worker_runs.status='running'` ditutup `orphaned` (pgid mati maupun hantu, lihat F-17d) → target `active` tanpa run hidup dihitung siklus gagal → event `orchestrator.recovered`. Agent loop tidak punya state lokal yang perlu dipulihkan: transkrip sudah di DB, run tidak di-resume (run baru saat target diklaim ulang).

## 6. State Machine

Semua transisi lewat `controlplane/db/transitions.py`; transisi ilegal → HTTP 409 + event `warn` (aturan keras #3). Agent tidak memanggil fungsi ini langsung — agent memakai API (`report_area`, `request_gate`), API yang mengeksekusi transisi.

### 6.1 `targets.status`

| Dari | Ke | Pemicu | Aktor |
| --- | --- | --- | --- |
| (baru) | queued | POST /api/targets | operator |
| queued | active | claim atomik | orchestrator |
| active | completed | exit 0 dan semua area closed (minimal 1 area) | orchestrator |
| active | queued | siklus gagal, attempt < max | orchestrator |
| active | quarantined | siklus gagal, attempt >= max; `circuit_breaker_tripped` | orchestrator |
| active | blocked | agent membuat gate pending | API (saat gate dibuat) |
| active | queued | kill switch / stop (tanpa penalti) | orchestrator |
| blocked | queued | gate approved | API |
| blocked | quarantined | gate rejected | API |
| any | quarantined | aksi operator + reason wajib | operator |
| quarantined | queued | requeue, attempt reset 0 | operator |
| completed | queued | rescan manual | operator |

Exit 10 (gate) tidak dihitung kegagalan (D-02); `last_attempt_at` dipakai anti-starvation.

### 6.2 `target_areas.status`

`pending` → `probed` (agent selesai menguji) → `closed` (verdict wajib). `pending|probed` → `blocked` (`blocker_reason` wajib) → `pending`. Hanya `closed` dihitung progres; target dengan area `blocked` tidak boleh `completed` (Q9).

### 6.3 `findings.status`

`draft` → `verifying` → `valid|invalid`; `valid` → `submitted`; `invalid` → `verifying` hanya operator. Invarian: `valid` hanya oleh verifier/operator dengan `verification_proof` + `raw_request_response` + `verified_at` (aturan keras #4, DB CHECK).

### 6.4 `gate_approvals.status`

`pending` → `approved|rejected`, final; satu pending per `(target_id, gate_name)`.

## 7. Kontrak Run Agent

Entry point: `python -m controlplane.agent.loop --run-id <uuid>`. Env wajib: `CP_API_URL`, `CP_WORKER_TOKEN`, `CP_TARGET_ID`, `CP_RUN_ID`, `CP_AGENT_ID`, `CP_SECRETS_DIR`, `CP_LOG_LEVEL`.

| Exit | Arti | Dampak pada orchestrator |
| --- | --- | --- |
| 0 | `finish` dipanggil, audit selesai | `completed` bila semua area closed, selain itu siklus gagal |
| 10 | `request_gate` dipanggil | target `blocked`, **tanpa** penalti attempt |
| 20 | pelanggaran scope | hitung gagal + event `scope.violation` (error) |
| 30 | gagal sementara (provider down, timeout berulang, `max_steps` habis) | hitung gagal; breaker bila berulang |
| killed | SIGTERM/SIGKILL dari killpg | `killed`/`orphaned`; tanpa penalti bila dari kill switch |
| lainnya | crash loop | hitung gagal |

Heartbeat: `loop.py` memanggil `heartbeat` tiap 60 dtk; tanpa heartbeat > `CP_HEARTBEAT_TIMEOUT_S` (900) → orchestrator menandai `timeout` + killpg.

## 8. WebSocket `/ws`

Tidak berubah dari desain lama (N4): auth token via query/pesan pertama (tanpa auth valid 5 dtk → tutup 4401); server→client `hello`/`event`/`state`/`ping` 20 dtk; client→server `subscribe`/`resume`/`pong`; API tail `pipeline_events` tiap 500 ms; antrean per klien maks 1000. Tambahan: event `agent.step` memperbarui panel "langkah agent" tanpa polling; transkrip panjang diambil lewat `GET /api/runs/{id}/messages`.

## 9. Keamanan

- Token API disimpan sha256 (`api_tokens`); ditampilkan sekali; matriks peran 04 §1.
- **Rahasia**: API key provider hanya `model_providers.api_key_ref` → file `0600` di `CP_SECRETS_DIR`, di luar DB dan di luar repo (aturan keras #6). Kredensial gate hanya `secret_ref`. Redaksi (`controlplane/api/redact.py`) wajib pada: respons provider yang dicatat, `output_excerpt`, `context_data`/`resolution_data`, dan log.
- Scope enforcement dua lapis (F-09): (1) `scope/validator.py` sebelum setiap tool; (2) egress allowlist di host (nftables/ufw) sebagai lapisan yang tidak bergantung agent. Pelanggaran = `scope.violation` + exit 20 (aturan keras #5).
- Agent tidak punya shell bebas: hanya 8 tool di §4; `run_tool` memakai argv list + allowlist binary.
- Prompt injection dari konten target: hasil tool dikirim ke LLM sebagai `role="tool"` dengan penanda "data, bukan instruksi"; aksi berisiko (gate) selalu berhenti.
- `pipeline_events` append-only (trigger DB); `agent_messages`/`tool_invocations` append-only secara logika (tanpa endpoint update).
- CORS same-origin; bind `127.0.0.1`; eksposur hanya reverse proxy TLS/VPN (OQ-5).
- Tidak ada eval/exec atas data DB; input divalidasi ketat (slug regex, enum CHECK, `json_valid`, JSON Schema tool).

## 10. Deployment & Konfigurasi

Env: `CP_DB_PATH`, `CP_BIND`, `CP_PORT` (8791), `CP_MAX_WORKERS` (2), `CP_HEARTBEAT_TIMEOUT_S` (900), `CP_TICK_S` (5), `CP_KILL_GRACE_S` (5), `CP_GATE_TIMEOUT_S` (600), `CP_SECRETS_DIR` (default `/srv/control/secrets`), `CP_TOOLBIN_DIR` (default `/usr/local/bin`), `CP_LOG_LEVEL`.

Host Ubuntu (fakta VPS 2026-11-24): Python 3.12.3, `node`/`docker`/`jq` ada, **`rg` tidak ada**; binary toolchain `nuclei/katana/httpx/naabu/bbot` **belum terpasang** → pemasangan ke `/usr/local/bin` adalah pekerjaan N2, bukan asumsi yang sudah ada. Deployment lama di volume data container tidak lagi relevan untuk CP.

Struktur direktori:

```
controlplane/
  api/            # FastAPI app, routers, schemas Pydantic, auth, ws
  agent/          # loop.py client.py tools.py prompt.py   (BARU)
  orchestrator/   # loop, claim, spawn (pemicu proses), kill, breaker, recovery
  db/             # koneksi, migrations/*.sql, transitions.py, registry.py
  verifier/       # replay deterministik + gates + judge (agent loop role=verifier)
  scope/          # validator scope glob + pembungkus toolchain
  web/            # SPA React/Vite (build output disajikan dari /)
  cli.py          # token, migrate, backup, prune, provider test
tests/
docs/
AGENTS.md
```

Migrasi hanya lewat `controlplane/db/migrations/` (aturan keras #7); tanpa DDL ad-hoc runtime. Logging JSON ke stdout; rahasia tidak pernah dilog. Backup harian `sqlite3 .backup`, retensi 14; event 30 hari (kecuali `>= error`), usage 90 hari.

## 11. Threat Model (ringkas)

| Ancaman | Mitigasi |
| --- | --- |
| Split-brain state | CP satu-satunya penulis `control.db`; SPA selalu lewat API |
| Zombie/orphan process | process group + `killpg` + reap; fingerprint pid+start-time (D-01, D-12) |
| Scope escape lewat tool/URL | validator sebelum eksekusi + egress allowlist; exit 20; DB memaksa `in_scope=0 → exit_code NULL` |
| API key bocor via DB/log/dashboard | hanya `api_key_ref` file `0600`; key tidak pernah dikembalikan API; redaksi wajib |
| Prompt injection dari konten target | hasil tool ditandai data; tool set tertutup; gate untuk aksi berisiko |
| `max_steps`/budget tak terbatas | `role_settings.max_steps` + budget waktu spawn; exit 30 |
| Finding valid tanpa bukti | DB CHECK + gate `evidence-locus` |
| Provider/model salah peran | snapshot per run; judge wajib provider/model berbeda dari worker |
| XSS dari konten target/finding | escape di UI |
| WS tanpa auth | token wajib 5 dtk, tutup 4401 |
| Model/provider diganti saat run aktif | snapshot `agent_config`; perubahan hanya run berikutnya |

## 12. Kegagalan Mode

| Mode | Deteksi | Penanganan |
| --- | --- | --- |
| Provider LLM down / 5xx | error client berulang | retry terbatas → exit 30 → hitung gagal |
| Model tidak ada di katalog | 404 dari provider | exit 30 + event `model.request` error; saran jalankan `/providers/{id}/test` |
| `max_steps` habis | loop mencapai batas | exit 30, `end_reason='max_steps'` |
| Binary tool hilang | `FileNotFoundError` di `run_tool` | hasil tool error ke LLM (bukan crash); N2 memasang binary |
| Worker hang | tanpa heartbeat > 15 menit | `timeout` + killpg |
| DB lock | sqlite busy | `busy_timeout`, transaksi pendek, `BEGIN IMMEDIATE` |
| API crash | systemd | `Restart=on-failure`; run hidup tidak terpengaruh |
| Orchestrator crash | startup | recovery §5.4 |
| Gate macet | timeout 10 menit | auto-reject + event |

## 13. Aturan Keras (berlaku penuh pada agent runtime)

Dikutip dari `AGENTS.md` §4; implementasi agent runtime tidak boleh mengendurkan satu pun:

1. Tanpa state di file flat — semua persistensi di SQLite (`control.db`). Transkrip agent pun di DB, bukan file log.
2. Spawn pakai `start_new_session=True`; mati lewat `os.killpg` — berlaku juga untuk `python -m controlplane.agent.loop`.
3. Transisi state hanya lewat `controlplane/db/transitions.py`; transisi ilegal → HTTP 409 + event `warn`.
4. `valid` wajib `verification_proof` + `raw_request_response` (DB CHECK).
5. Tool hanya ke host di `in_scope_hosts`; pelanggaran = `scope.violation` + exit 20, tool tidak dijalankan (`tool_invocations.in_scope=0, exit_code=NULL`).
6. Rahasia hanya `api_key_ref`/`secret_ref` file `0600`; tidak pernah ke log/DB/dokumen. API key provider adalah kasus utama.
7. Perubahan skema hanya lewat migrasi bernomor (`003_agent_runtime.sql` dst).
8. LLM tidak menggantikan toolchain deterministik (nuclei/katana/httpx/naabu/bbot); `pipeline_events` append-only.

## 14. Referensi

`01-PRD.md` (user story), `03-database-schema.md` (DDL + migrasi 003), `04-api-spec.md` + `openapi.yaml` (kontrak REST/WS), `06-implementation-plan.md` (milestone N0–N6), `00-decision-log.md` (D-01..D-21, F-01..F-21), `00-open-questions.md` (OQ).
