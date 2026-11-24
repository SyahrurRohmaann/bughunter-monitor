# AGENTS.md

Aturan kerja agent saat membangun code di repo ini. Sumber keputusan: `docs/00-decision-log.md` (final), `docs/00-open-questions.md` (belum tertutup). Spesifikasi: `docs/01-PRD.md`, `docs/02-technical-design.md`, `docs/03-database-schema.md`, `docs/04-api-spec.md` + `docs/openapi.yaml`, `docs/06-implementation-plan.md`.

## 1. Ringkasan proyek (3 kalimat)

Control plane untuk pipeline audit keamanan otonom: satu sumber status (SQLite WAL `control.db`), supervisor proses deterministik (process-group isolation), gate persetujuan manusia, dan dashboard realtime. Menggantikan pipeline file-flat lama (`targets.json`, `state.json`, monitor-hub) yang mengalami split-brain state, zombie process, deadlock re-queue, dan write I/O besar. Dua proses terpisah — `controlplane-api` (FastAPI, port 8791) dan `controlplane-orchestrator` (daemon Python) — berbagi DB yang sama.

## 2. Perintah (berlaku setelah M0 scaffold; sebelum M0 belum ada — jangan bohong)

```bash
# setup (sekali)
python -m venv .venv && .venv\Scripts\activate      # Windows; Linux: source .venv/bin/activate
pip install -r requirements.txt
python -m controlplane.cli migrate                  # jalankan migrasi DB

# run
python -m controlplane.cli api                      # ASGI di 127.0.0.1:8791 (CP_PORT)
python -m controlplane.cli orchestrator             # daemon penklaim + spawner

# test & lint
pytest tests/ -x
ruff check controlplane/ tests/
```

Perintah di atas adalah kontrak M0 — jika belum ada, scaffold dulu sebelum klaim "berjalan". Toolchain deterministik (nuclei, katana, httpx, naabu, bbot) tetap dipakai; LLM hanya untuk penalaran, triage, dan drafting laporan.

## 3. Peta direktori

```
controlplane/
  api/            # FastAPI app, routers, schemas (Pydantic), auth, ws
  orchestrator/   # loop, claim, spawn, kill, breaker, recovery, worker_prompt.md
  db/             # koneksi, migrations/*.sql (NNN_nama.sql), queries
  verifier/       # replay deterministik PoC (profil Hermes ahmed)
  scope/          # validator scope glob + wrapper toolchain
  web/            # SPA React/Vite (build output disajikan dari /)
  cli.py          # token, migrate, backup, prune
tests/
docs/
AGENTS.md
```

## 4. Aturan keras (langgar = reject)

1. Dilarang menyimpan status di file flat (`targets.json`, `state.json`, marker `NEED_WORK`, `BLOCKED.md`). Semua persistensi lewat SQLite WAL.
2. Semua spawn proses memakai process group (`start_new_session=True`); mati lewat `os.killpg(pgid, ...)`. Dilarang `pkill -f` tanpa anchor, `killall`, atau mati berdasarkan nama proses.
3. Transisi state hanya lewat fungsi state machine terpusat; dilarang `UPDATE ... SET status` langsung dari handler. Transisi ilegal → HTTP 409 + event `warn`.
4. Dilarang menandai finding `valid` tanpa `verification_proof` + `raw_request_response` (ditanggung DB CHECK, bukan hanya kode).
5. Dilarang menjalankan tool terhadap host di luar `in_scope_hosts` target aktif (wrapper validator glob; pelanggaran = `scope.violation` + exit 20).
6. Dilarang mencatat rahasia ke log, DB, atau dokumen. Kredensial gate hanya sebagai `secret_ref` ke file `0600` di luar DB; redaksi otomatis saat ingest.
7. Perubahan skema hanya lewat file migrasi bernomor di `controlplane/db/migrations/`, dicatat di `schema_migrations`. Tanpa DDL ad-hoc di runtime.
8. Toolchain deterministik tidak diganti oleh LLM. `pipeline_events` append-only (trigger DB melarang UPDATE/DELETE).

## 5. Definition of Done per task

- Tes lulus (termasuk tes transisi ilegal bila menyentuh state machine).
- Lint bersih (`ruff`).
- Dokumen terkait diperbarui (schema/API/design bila ada perubahan kontrak).
- `docs/00-decision-log.md` diisi bila ada penyimpangan dari keputusan tercatat.

## 6. Protokol bertanya

Jika persyaratan tidak jelas atau ada `[OPEN]` di `docs/00-open-questions.md` yang bergantung pada pekerjaanmu: **berhenti dan tanya**, jangan menebak. Menebak = pekerjaan ulang.

## 7. Kebiasaan commit

Commit kecil per task ID. Pesan: `<task-id>: <ringkasan verba>`. Satu task = satu commit yang bisa di-review.
