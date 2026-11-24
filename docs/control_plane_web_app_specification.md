# TECHNICAL SPECIFICATION & ARCHITECTURE BLUEPRINT
## Autonomous Security Audit Pipeline: Control Plane & Unified Web Dashboard

- **Target System:** Orchestrator & Control Plane for Autonomous Agent Pipelines
- **Architecture Paradigm:** Single-Source-of-Truth (SSOT) via SQLite (WAL), Process-Group Supervisor, Event-Driven WebSocket Telemetry, and Unified Web Dashboard.
- **Audience:** AI Agents (Hermes, Claude, GPT, DeepSeek) & System Engineers.

---

## 1. SYSTEM OBJECTIVE & ARCHITECTURAL PHILOSOPHY

### 1.1 Core Problems Solved
Pipeline berbasis script filesystem sebelumnya mengalami empat masalah struktural:
1. **Split-Brain State:** Konflik status antara file JSON flat (`targets.json`, `state.json`) dan SQLite (`control.db`).
2. **Zombie Process Leakage:** Subproses turunan (seperti headless browser atau MCP node) tertinggal ketika worker mati, memicu kehabisan memori (OOM).
3. **Deadlock & Starvation:** Target yang gagal menutup area pengujian terjebak dalam siklus *re-queue* tanpa henti.
4. **I/O Overhead:** Penulisan ulang file JSON berukuran megabyte pada setiap event menghasilkan lonjakan write I/O pada storage disk.

### 1.2 Architectural Principles
* **Single Source of Truth (SSOT):** Seluruh status, lock, antrean, dan log tersimpan secara atomik di dalam `control.db` (SQLite mode WAL). File marker filesystem (`NEED_WORK`, `BLOCKED.md`, `.killed_by_supervisor.*`) dihapus sepenuhnya.
* **Deterministic Process Lifecycles:** Eksekusi worker diisolasi menggunakan *POSIX Process Groups* (`os.setpgrp`). Penghentian proses worker wajib mematikan seluruh subproses secara tuntas menggunakan `os.killpg()`.
* **Fail-Safe & Circuit Breaking:** Setiap target memiliki kuota kegagalan terukur (`max_attempts`). Target bermasalah dikarantina secara otomatis tanpa memblokir antrean target lain.
* **Strict Gate Protocol:** Agen LLM tidak diizinkan mengubah status kritis tanpa melewati verifikasi deterministik (Proof-of-Concept verification dan approval human-in-the-loop).

---

## 2. DATABASE SPECIFICATION (SSOT DATA MODEL)

Gunakan satu file database SQLite: `/opt/data/control/control.db` dengan pengaturan:
```sql
PRAGMA journal_mode = WAL;
PRAGMA busy_timeout = 5000;
PRAGMA synchronous = NORMAL;
PRAGMA foreign_keys = ON;
```

### 2.1 Schema Definition (DDL)

```sql
-- 1. Master Target Management
CREATE TABLE IF NOT EXISTS targets (
    id TEXT PRIMARY KEY,                       -- e.g. "todoist", "program-alpha"
    program_name TEXT NOT NULL,
    platform TEXT NOT NULL,                    -- "hackerone", "bugcrowd", "vdp", "internal"
    asset_type TEXT NOT NULL,                  -- "web", "api", "mobile", "cidr"
    primary_host TEXT NOT NULL,
    in_scope_hosts TEXT NOT NULL,              -- JSON array: ["*.example.com", "api.example.com"]
    status TEXT NOT NULL DEFAULT 'queued',     -- 'queued', 'active', 'blocked', 'completed', 'quarantined'
    login_required INTEGER DEFAULT 0,          -- 0 or 1
    login_gate_note TEXT,
    attempt_count INTEGER DEFAULT 0,
    max_attempts INTEGER DEFAULT 3,
    last_attempt_at TIMESTAMP,
    created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
    updated_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
);

-- 2. Scoped Audit Areas (replaces areas.json)
CREATE TABLE IF NOT EXISTS target_areas (
    id TEXT PRIMARY KEY,                       -- e.g. "todoist:app.todoist.com"
    target_id TEXT NOT NULL REFERENCES targets(id) ON DELETE CASCADE,
    scope TEXT NOT NULL,
    bug_classes TEXT NOT NULL,                 -- JSON array: ["idor", "auth", "sqli"]
    status TEXT NOT NULL DEFAULT 'pending',    -- 'pending', 'probed', 'closed', 'blocked'
    blocker_reason TEXT,
    verdict TEXT,
    updated_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
);

-- 3. Telemetry & Event Log (replaces state.json array)
CREATE TABLE IF NOT EXISTS pipeline_events (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    target_id TEXT REFERENCES targets(id) ON DELETE SET NULL,
    agent_id TEXT NOT NULL,                    -- e.g. "worker1", "supervisor", "verifier"
    event_type TEXT NOT NULL,                  -- "task.started", "tool.call", "finding.created", "gate.blocked"
    severity TEXT NOT NULL DEFAULT 'info',     -- "info", "warn", "error", "critical"
    payload TEXT NOT NULL,                     -- JSON payload data
    created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
);

CREATE INDEX IF NOT EXISTS idx_events_target_time ON pipeline_events(target_id, created_at DESC);
CREATE INDEX IF NOT EXISTS idx_events_type ON pipeline_events(event_type);

-- 4. Vulnerability Findings & Submissions
CREATE TABLE IF NOT EXISTS findings (
    id TEXT PRIMARY KEY,                       -- UUID v4
    target_id TEXT NOT NULL REFERENCES targets(id) ON DELETE CASCADE,
    area_id TEXT REFERENCES target_areas(id),
    title TEXT NOT NULL,
    bug_class TEXT NOT NULL,
    severity TEXT NOT NULL,                    -- "low", "medium", "high", "critical"
    status TEXT NOT NULL DEFAULT 'draft',      -- 'draft', 'verifying', 'valid', 'invalid', 'submitted'
    poc_markdown TEXT NOT NULL,
    raw_request_response TEXT,
    verification_proof TEXT,
    created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
    verified_at TIMESTAMP
);

-- 5. Human & Machine Approvals (Gates)
CREATE TABLE IF NOT EXISTS gate_approvals (
    id TEXT PRIMARY KEY,                       -- UUID v4
    target_id TEXT NOT NULL REFERENCES targets(id),
    gate_name TEXT NOT NULL,                   -- "registration_captcha", "exploit_verification", "scope_expansion"
    required_action TEXT NOT NULL,             -- "manual_token_input", "approve_scope", "confirm_poc"
    status TEXT NOT NULL DEFAULT 'pending',    -- 'pending', 'approved', 'rejected'
    context_data TEXT,                         -- JSON context
    resolution_data TEXT,                      -- JSON response from operator
    created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
    resolved_at TIMESTAMP
);

-- 6. System Runtime State & Killswitches
CREATE TABLE IF NOT EXISTS runtime_switches (
    key TEXT PRIMARY KEY,
    value TEXT NOT NULL,                       -- e.g. "active", "paused", "drain"
    updated_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
);

INSERT OR IGNORE INTO runtime_switches (key, value) VALUES 
('scheduler_status', 'active'),
('kill_switch_active', '0'),
('drain_mode', '0');
```

---

## 3. ORCHESTRATOR & PROCESS LIFECYCLE (PYTHON DAEMON)

Gantikan `supervisor.sh` dengan daemon berbasis Python (`/opt/data/scripts/orchestrator.py`).

### 3.1 Process Management Architecture

```
                 +--------------------------------+
                 |  orchestrator.py (Supervisor)  |
                 |      Polls SQLite & Controls   |
                 +---------------+----------------+
                                 |
           +---------------------+---------------------+
           | fork() + os.setpgrp() (New Process Group) |
           v                                           v
+-----------------------+                   +-----------------------+
|  Worker Process Tree  |                   |  Verifier Tree (Ahmed)|
|  - Hermes Agent CLI   |                   |  - Deterministic PoC  |
|  - Headless Browser   |                   |  - Output Validation  |
|  - Scan Tooling Bin   |                   +-----------------------+
+-----------------------+
```

### 3.2 Process Isolation Rules
* **Process Group Creation:** Subproses wajib dipanggil dengan `preexec_fn=os.setpgrp` (POSIX) untuk menjamin isolasi grup proses.
* **Deterministic Termination:** Pembersihan proses worker wajib mengeksekusi:
  ```python
  import os, signal

  def kill_process_tree(pgid: int):
      try:
          os.killpg(pgid, signal.SIGTERM)
          # Berikan grace period 5 detik sebelum SIGKILL
      except ProcessLookupError:
          pass
  ```
* **Liveness Probe (Non-CPU Dependent):** Jangan gunakan utilitas CPU murni untuk mendeteksi *hang*. Liveness ditentukan oleh *Heartbeat Timestamp* di tabel `pipeline_events`. Jika worker tidak memancarkan event selama > 15 menit, tandai sebagai *timeout* dan lakukan rotasi proses.

### 3.3 Circuit Breaker Policy
```
Setiap kali siklus worker selesai:
  IF exit_code == 0 AND all_areas_closed:
      Set target.status = 'completed'
  ELSE:
      target.attempt_count += 1
      IF target.attempt_count >= target.max_attempts:
          Set target.status = 'quarantined'
          Log event "circuit_breaker_tripped"
      ELSE:
          Set target.status = 'queued'
```

---

## 4. BACKEND API SPECIFICATION (CONTROL PLANE ENGINE)

Dijalankan sebagai ASGI service tunggal (FastAPI / Starlette) di port `8790`.

### 4.1 Core REST Endpoints

| Endpoint | Method | Role | Description |
|---|---|---|---|
| `/healthz` | GET | System | Healthcheck status host, DB connection, and worker pid. |
| `/api/targets` | GET | Dashboard | Mengambil daftar target terkelola beserta filter status. |
| `/api/targets` | POST | Operator | Mendaftarkan target baru ke dalam antrean atomik. |
| `/api/targets/{id}/quarantine` | POST | Operator | Memindahkan target ke status karantina secara manual. |
| `/api/gate/check/{target_id}` | GET | Worker | Gate query: cek apakah target ditahan, dipause, atau diizinkan. |
| `/api/gate/approvals` | GET/POST | Operator | Polling dan pemecahan pending approval (captcha/gate). |
| `/api/findings` | GET | Dashboard | Mengambil temuan kerentanan tervalidasi. |
| `/api/findings/ingest` | POST | Worker/Telemetry | Ingest draf temuan beserta bukti PoC. |
| `/api/telemetry/event` | POST | Worker | Ingest event log atomic ke `pipeline_events`. |
| `/api/control/switch` | POST | Operator | Mengubah status `kill_switch_active` atau `scheduler_status`. |

### 4.2 WebSocket Telemetry (`/ws`)
* Menyediakan koneksi real-time untuk stream event dashboard.
* Setiap row baru pada `pipeline_events` dipancarkan secara non-blocking via WebSocket broadcast ke browser admin yang terhubung.

---

## 5. CONTROL PANEL WEB APPLICATION (SINGLE-PAGE UI)

Aplikasi frontend disajikan sebagai SPA mandiri dari endpoint root backend (`/`).

### 5.1 Dashboard Layout Components
1. **Global Control Header:**
   - Status Orchestrator (Running / Idle / Paused).
   - Global Kill-Switch Button (Red toggle dengan proteksi konfirmasi).
   - Rate limit visualizer & active token usage count.
2. **Target Pipeline Kanban:**
   - Kolom: `Queued` | `Active Processing` | `Blocked / Waiting Gate` | `Quarantined` | `Completed`.
   - Card menampilkan progress persentase area yang tertutup (`target_areas`).
3. **Interactive Gate / Approval Modal:**
   - Popup khusus ketika target membutuhkan intervensi (contoh: bypass Turnstile manual, penyediaan auth session, atau approval scope baru).
4. **Vulnerability Triage Deck:**
   - Tabel temuan dengan filter bug class (IDOR, SQLi, SSRF, Auth, Logic).
   - Split view: Markdown report di sisi kiri, raw request/response proof di sisi kanan.
5. **Realtime System Log Stream:**
   - Terminal-like window yang menampilkan live log dari WebSocket.

---

## 6. INSTRUCTIONS FOR THE AI AGENT (BUILDER & WORKER PROMPT PROTOCOL)

Bila dokumen ini dieksekusi oleh model AI (Hermes / Worker / Subagent), AI wajib mengikuti direktif operasional berikut:

### 6.1 Directives for Development / Refactoring
```text
[DIRECTIVE: ENVIRONMENT INTEGRITY]
1. DO NOT revert to flat-file state storage (targets.json or state.json). All persistence logic must route via SQLite transactions using WAL mode.
2. When managing OS processes, always enforce process group management. Never issue unanchored 'pkill -f' commands that risk terminating the caller or supervisor.
3. Keep the deterministic toolchain intact (nuclei, katana, httpx, naabu, bbot). Use LLM capabilities exclusively for reasoning, context triage, and structured report drafting.
4. Maintain deterministic verification: No vulnerability may be marked as 'valid' without reproducible request/response telemetry.
```

### 6.2 Context Recovery Hook
Jika agen kehilangan detail implementasi atau master environment, baca referensi konfigurasi langsung pada file:
- `/opt/data/profiles/joni/profile.yaml` (Konfigurasi profil & model default).
- `/opt/data/tools/bounty/bin/bounty-env.sh` (Environment variabel toolchain & seclists).
- Endpoint LLM gateway internal: `https://9router.syahrurrohman.my.id/v1`.