# Runbook Operasional — Control Plane

**Sasaran pembaca:** operator tunggal (Q5) di host Ubuntu. Prosa Indonesia, perintah apa adanya.
**Tidak ada rahasia di dokumen ini.** Semua perintah yang menyentuh key hanya menunjuk *path*, tidak pernah mencetak nilai.

Konvensi placeholder:

| Placeholder | Nilai produksi (default) |
| --- | --- |
| `$CP_ROOT` | `/opt/controlplane` |
| `$CP_ENV` | `/etc/controlplane/controlplane.env` |
| `$CP_DB` | `/srv/control/data/control.db` |
| `$CP_SECRETS` | `/srv/control/secrets` |
| `$CP_API` | `http://127.0.0.1:8791` |

Cek cepat keadaan:

```bash
systemctl status controlplane-api controlplane-orchestrator --no-pager
curl -s http://127.0.0.1:8791/healthz | python3 -m json.tool
sqlite3 "$CP_DB" "SELECT key, value FROM runtime_switches;"
sqlite3 "$CP_DB" "SELECT id, status, role, target_id, pid, pgid, started_at FROM worker_runs ORDER BY started_at DESC LIMIT 10;"
```

`/healthz` menampilkan `orchestrator.state` (`active` bila heartbeat orchestrator segar — umur ≤ `CP_ORCH_STALE_S` detik; `stale` bila terlambat; `unknown` bila belum pernah jalan), `pid` proses orchestrator sebenarnya (dari heartbeat DB, bukan pid API), dan daftar `workers`.

---

## 1. Mengganti provider / API key

Tujuan: provider baru atau rotasi key lama **tanpa pernah mencetak key** dan **tanpa mengubah run yang sedang berjalan**.

### 1a. Menambah provider baru (lewat UI/API — jalur normal)

Key dikirim **sekali** di body request; API menulisnya ke `$CP_SECRETS/provider-<uuid>.key` mode 0600 dan hanya menyimpan path.

```bash
read -rsp "API key provider baru: " CP_KEY; echo
curl -sS -X POST "$CP_API/api/providers" \
  -H "Authorization: Bearer $OP_TOKEN" \
  -H "Content-Type: application/json" \
  --data "$(python3 -c 'import json,os;print(json.dumps({"name":"9router-vps-2","base_url":"https://9router.example/v1","api_key":os.environ["CP_KEY"]}))')" \
  | python3 -m json.tool
unset CP_KEY
```

Bila berhasil: `201` dengan `{id, name, base_url, ...}` — **tanpa** `api_key`, tanpa `api_key_ref`.

Verifikasi key benar-benar terbaca (tanpa menampilkan nilainya):

```bash
PROVIDER_ID=<id-dari-respons>
curl -sS -X POST "$CP_API/api/providers/$PROVIDER_ID/test" \
  -H "Authorization: Bearer $OP_TOKEN" | python3 -m json.tool
# Diharapkan: {"ok": true, "latency_ms": ..., "models": [...]}
```

### 1b. Merotasi key pada provider yang sama

`PATCH /api/providers/{id}` dengan `{"api_key": "<baru>"}`. File key ditimpa atomik; `api_key_ref` tidak berubah. Tidak ada downtime.

```bash
read -rsp "API key baru: " CP_KEY; echo
curl -sS -X PATCH "$CP_API/api/providers/$PROVIDER_ID" \
  -H "Authorization: Bearer $OP_TOKEN" -H "Content-Type: application/json" \
  --data "$(python3 -c 'import json,os;print(json.dumps({"api_key":os.environ["CP_KEY"]}))')"
unset CP_KEY
curl -sS -X POST "$CP_API/api/providers/$PROVIDER_ID/test" -H "Authorization: Bearer $OP_TOKEN"
```

**Penting:** run yang sudah berjalan memakai snapshot (`worker_runs.provider_id`, `model_id`, `agent_config`). Rotasi key **tidak** mengubah run berjalan. Run baru memakai key baru.

### 1c. Mengganti provider default untuk sebuah peran

```bash
curl -sS -X PATCH "$CP_API/api/settings/roles/worker" \
  -H "Authorization: Bearer $OP_TOKEN" -H "Content-Type: application/json" \
  -d '{"provider_id":"<uuid>","model_id":"<model>","temperature":0.2,"max_steps":60}'
```

Aturan yang ditegakkan API:

- `model_id` wajib ada di `model_catalog` provider itu → jalankan `/test` dulu.
- `role=judge` **wajib** provider/model berbeda dari `worker` (F-21) → `422 judge_lane_conflict` bila sama.

### 1d. Memeriksa berkas rahasia tanpa membuka isinya

```bash
ls -l "$CP_SECRETS"                      # jumlah file, mode (0600), owner
python3 -m controlplane.cli secret-dir-check     # mode 0700 + writable + jumlah file
# JANGAN: cat "$CP_SECRETS"/*.key
```

### 1e. Key hilang / file rusak

Gejala: run berakhir exit 30, event `model.response` `{error:"provider", detail:"api_key_ref tidak bisa dibaca"}` (`agent/loop.py`).

```bash
sqlite3 "$CP_DB" "SELECT event_type, payload, created_at FROM pipeline_events
  WHERE event_type='model.response' ORDER BY id DESC LIMIT 5;"
ls -l "$CP_SECRETS/provider-<uuid>.key"
```

Perbaiki dengan `PATCH` key (1b) — jangan menebak isi file lama.

---

## 2. Provider down / gateway 429 / 503

### 2a. Membedakan gejala

| Gejala di DB | Arti | Tindakan |
| --- | --- | --- |
| `model.response {error:"http", status:429}` | rate limit | kurangi konkurensi (lihat 2c) |
| `model.response {error:"http", status:503}` | gateway/provider down | 2b |
| `model.response {error:"timeout"}` | lambat / slot menggantung | 2b, curigai gateway |
| `model.response {error:"provider", detail:"gagal terhubung…"}` | tak bisa mencapai `base_url` | cek jaringan gateway |
| Run `timeout` (`no heartbeat > 900s`) | macet total | 2b |

```bash
sqlite3 "$CP_DB" "SELECT severity, event_type, payload, created_at FROM pipeline_events
  WHERE event_type IN ('model.response','model.request') ORDER BY id DESC LIMIT 20;"
```

Pada kegagalan provider, agent **tidak** retry dalam proses: `agent/client.py` melempar `ProviderHTTPError`/`ProviderTimeout`, dan loop menulis event lalu keluar `EXIT_STEPS` (30). Target dikembalikan ke antrean oleh breaker orchestrator; `attempt_count` bertambah. Provider yang mati lama akan menghabiskan `max_attempts` dan **mengarantina target** — pantau `circuit_breaker_tripped`.

Hentikan pendarahan dulu:

```bash
# jeda klaim baru, worker berjalan dibiarkan selesai
curl -sS -X POST "$CP_API/api/control/switch" -H "Authorization: Bearer $OP_TOKEN" \
  -H "Content-Type: application/json" -d '{"key":"scheduler_status","value":"paused"}'
```

### 2b. Gateway menggantung (pelajaran nyata)

**Gejala:** request `model.request` tercatat, tetapi `model.response` tidak pernah datang dan `worker_runs.last_heartbeat_at` tidak bergerak. Banyak run "in-flight" yang **tidak menghasilkan output apa pun** secara bersamaan.

**Diagnosis:** ini **bukan** bug agent. In-flight yang tidak bergerak = **bug gateway di sisi provider**: koneksi diterima tetapi tidak dilayani (slot menggantung). Agent menunggu sampai `httpx` timeout, lalu exit.

```bash
# hitung run yang hidup tapi heartbeat basi
sqlite3 "$CP_DB" "SELECT id, target_id, pid, pgid,
  (strftime('%s','now') - strftime('%s', last_heartbeat_at)) AS idle_s
  FROM worker_runs WHERE status='running' ORDER BY idle_s DESC;"
```

Bila `idle_s` besar untuk banyak run sekaligus sementara CPU host rendah → gateway, bukan worker.

**Tindakan:**

```bash
# 1. hentikan klaim baru
curl -sS -X POST "$CP_API/api/control/switch" -H "Authorization: Bearer $OP_TOKEN" \
  -H "Content-Type: application/json" -d '{"key":"scheduler_status","value":"paused"}'

# 2. matikan run yang menggantung satu per satu (killpg per process group)
for RUN in $(sqlite3 "$CP_DB" "SELECT id FROM worker_runs WHERE status='running'"); do
  curl -sS -X POST "$CP_API/api/runs/$RUN/stop" -H "Authorization: Bearer $OP_TOKEN"; echo
done

# 3. restart gateway DI SISI PROVIDER (bukan di host CP), lalu uji
curl -sS -X POST "$CP_API/api/providers/$PROVIDER_ID/test" -H "Authorization: Bearer $OP_TOKEN"

# 4. bila sehat, lanjutkan
curl -sS -X POST "$CP_API/api/control/switch" -H "Authorization: Bearer $OP_TOKEN" \
  -H "Content-Type: application/json" -d '{"key":"scheduler_status","value":"active"}'
```

**Restart gateway melepas slot menggantung.** Sebelum restart, run yang macet tetap menahan slot di sisi gateway; setelah restart slot dilepas dan request baru dilayani. Catat kejadian ini di `pipeline_events` lewat `POST /api/telemetry/event` (event `switch.changed` atau `usage.reported` sesuai registry; jangan mengarang jenis baru).

### 2c. 429 berulang (rate limit)

- Turunkan konkurensi: `CP_MAX_WORKERS=1` di `$CP_ENV` lalu `systemctl restart controlplane-orchestrator`. Nilai dibaca saat modul dimuat.
- Naikkan jeda klaim: `CP_TICK_S`.
- Periksa `/api/usage` — **catatan:** per 2026-11-25 endpoint ini gagal 500 karena alias SQL `AS to` (temuan SA-02 di `docs/security-audit.md`); pakai query langsung:

```bash
sqlite3 "$CP_DB" "SELECT date(window_start,'localtime') d, provider,
  SUM(tokens_in), SUM(tokens_out), SUM(requests)
  FROM usage_counters WHERE window_start >= datetime('now','-1 day') GROUP BY d, provider;"
```

---

## 3. Runaway agent (loop tak terkendali)

**Gejala:** satu target memakai CPU/jaringan terus-menerus, `pipeline_events` dibanjiri `agent.step`, atau run jauh melewati `max_steps`.

### 3a. Temukan run-nya

```bash
# run hidup + target + pgid
sqlite3 "$CP_DB" "SELECT r.id, r.target_id, r.role, r.pid, r.pgid, r.last_heartbeat_at
  FROM worker_runs r WHERE r.status='running';"

# langkah terakhir run tertentu
sqlite3 "$CP_DB" "SELECT seq, role, substr(content,1,120) FROM agent_messages
  WHERE run_id='<RUN_ID>' ORDER BY seq DESC LIMIT 10;"

# tool terakhir yang dipanggil
sqlite3 "$CP_DB" "SELECT seq, tool_name, target_host, exit_code, duration_ms, created_at
  FROM tool_invocations WHERE run_id='<RUN_ID>' ORDER BY seq DESC LIMIT 10;"
```

`max_steps` membatasi jumlah langkah (default 60, `role_settings.max_steps` per peran). Run yang menyentuh batas keluar `EXIT_STEPS` (30) dan menulis `agent.step {stopped:"max_steps"}`.

### 3b. Hentikan satu run

```bash
curl -sS -X POST "$CP_API/api/runs/<RUN_ID>/stop" -H "Authorization: Bearer $OP_TOKEN"
```

Ini memanggil `os.killpg(pgid, SIGTERM)` dan menandai run `killed` dengan `end_reason='operator_stop'` — termasuk mematikan cucu proses toolchain (aturan keras #2).

### 3c. Hentikan semuanya (kill switch)

Dialog UI meminta mengetik **`KILL`**; lewat API, `confirm:true` wajib:

```bash
curl -sS -X POST "$CP_API/api/control/switch" -H "Authorization: Bearer $OP_TOKEN" \
  -H "Content-Type: application/json" \
  -d '{"key":"kill_switch_active","value":1,"confirm":true}'
```

**Baca batasnya (temuan SA-16):** kill switch **tidak** memanggil `killpg` pada run yang sedang berjalan. Ia (a) menghentikan klaim/spawn baru, (b) membuat agent berhenti kooperatif di langkah berikutnya, (c) membuat `gate/check` menjawab `deny`. Run yang macet di dalam panggilan LLM/tool panjang **tidak langsung mati**. Setelah menekan kill switch, **selalu** lanjutkan dengan `runs/{id}/stop` untuk setiap run `running` (loop di §2b langkah 2).

Reset wajib eksplisit:

```bash
curl -sS -X POST "$CP_API/api/control/switch" -H "Authorization: Bearer $OP_TOKEN" \
  -H "Content-Type: application/json" \
  -d '{"key":"kill_switch_active","value":0,"confirm":true}'
```

Verifikasi tidak ada proses yatim:

```bash
sqlite3 "$CP_DB" "SELECT COUNT(*) FROM worker_runs WHERE status='running';"   # -> 0
ps -eo pid,pgid,cmd | grep -E "controlplane\.agent\.loop|nuclei|katana|naabu|bbot" | grep -v grep
# Diharapkan kosong. Bila ada sisa, matikan per process group: kill -TERM -- -<pgid>
```

---

## 4. Recovery setelah crash orchestrator

Saat `controlplane-orchestrator` start, `controlplane.orchestrator.recovery.recover()` berjalan sekali:

1. setiap `worker_runs` berstatus `running` diperiksa; process groupnya masih hidup → `killpg`; keduanya ditandai `orphaned`;
2. target `active` tanpa run hidup dihitung siklus gagal (`attempt_count+1`);
3. satu event `orchestrator.recovered` berisi jumlah yang dipulihkan (`agent_id="orchestrator"`, `severity=warn`).

Verifikasi setelah restart:

```bash
systemctl restart controlplane-orchestrator
sqlite3 "$CP_DB" "SELECT payload, created_at FROM pipeline_events
  WHERE event_type='orchestrator.recovered' ORDER BY id DESC LIMIT 1;"
sqlite3 "$CP_DB" "SELECT status, COUNT(*) FROM worker_runs GROUP BY status;"
ps -eo pid,pgid,cmd | grep controlplane.agent.loop | grep -v grep   # diharapkan kosong
```

Interpretasi payload:

- `orphaned_runs` — daftar run yang ditutup `orphaned` (bisa kosong);
- `failed_cycles` — jumlah target `active` yang dikembalikan ke antrean;
- `recovered` — total gabungan.

Bila `orphaned_count` besar berulang setiap restart, orchestrator **crash-loop** — periksa `journalctl -u controlplane-orchestrator -n 200` sebelum menaikkan `RestartSec`.

Catatan: `recover()` juga dipanggil di jalur `cli orchestrator` sebelum `run_forever()`, sehingga restart manual dan systemd berperilaku sama.

---

## 5. Backup dan restorasi

### 5a. Membuat backup

```bash
sudo -u controlplane python3 -m controlplane.cli backup
# backup: tersimpan /srv/control/data/backups/control-20261125-033000.db
# backup: retensi 14; dipangkas=1; tersisa=14
```

**Mengapa bukan `cp`/`shutil.copy2`:** DB berjalan dalam mode WAL. Menyalin berkas `control.db` saat ada penulis dapat menghasilkan salinan tanpa halaman WAL terkini — salinan **rusak secara senyap**. Perintah di atas memakai `sqlite3.Connection.backup()`, yang mengambil snapshot konsisten walau ada penulis aktif. Retensi 14 dikelola perintah yang sama; salinan yang baru dibuat tidak pernah dihapus.

Jadwal harian: `backup.timer` (03:30 UTC, `Persistent=true`).

```bash
systemctl list-timers backup.timer --no-pager
sudo -u controlplane python3 -m controlplane.cli backup --dry-run   # hitung tanpa menyalin
```

Yang **tidak** ikut backup: `$CP_SECRETS` (file key). Backup DB tanpa direktori rahasia **tidak bisa dipakai** untuk memanggil provider — key adalah file terpisah dan harus di-backup terpisah (mis. `rsync` ke media terenkripsi, di luar cakupan runbook ini).

### 5b. Restorasi

```bash
# 1. hentikan kedua service — tidak boleh ada penulis saat berkas diganti
sudo systemctl stop controlplane-orchestrator controlplane-api

# 2. simpan DB sekarang (jangan ditimpa tanpa cadangan)
sudo -u controlplane cp -p "$CP_DB" "$CP_DB.pre-restore-$(date +%Y%m%d-%H%M%S)"

# 3. ganti dengan salinan backup
sudo -u controlplane cp -p /srv/control/data/backups/control-YYYYMMDD-HHMMSS.db "$CP_DB"
# hapus sidecar WAL lama agar tidak bercampur dengan DB yang dipulihkan
sudo rm -f "$CP_DB-wal" "$CP_DB-shm"

# 4. pastikan skema mutakhir (idempoten; aman bila backup sudah versi terbaru)
sudo -u controlplane python3 -m controlplane.cli migrate

# 5. integritas
sudo sqlite3 "$CP_DB" "PRAGMA integrity_check;"          # -> ok
sudo sqlite3 "$CP_DB" "SELECT MAX(version) FROM schema_migrations;"   # -> 4

# 6. start ulang
sudo systemctl start controlplane-api controlplane-orchestrator
curl -s http://127.0.0.1:8791/healthz | python3 -m json.tool
```

Restorasi membawa kembali `worker_runs` berstatus `running` dari snapshot. Recovery (§4) akan menutupnya sebagai `orphaned` — itu benar: prosesnya tidak ada lagi. Tidak perlu menghapus baris manual.

Setelah restorasi, periksa konsistensi rahasia: setiap `model_providers.api_key_ref` harus menunjuk file yang ada.

```bash
sqlite3 "$CP_DB" "SELECT id, api_key_ref FROM model_providers;" | while IFS='|' read -r id p; do
  [ -r "$p" ] && echo "ok      $id" || echo "HILANG  $id -> $p"
done
```

---

## 6. Memutar token API

Token mentah hanya tampil sekali saat dibuat; DB menyimpan sha256. Rotasi = buat baru, ganti di klien, cabut lama.

```bash
# 1. buat token baru (catat nilai yang tampil SEKARANG)
sudo -u controlplane python3 -m controlplane.cli token create --name operator-2 --role operator

# 2. pakai token baru di klien/SPA (Authorization: Bearer <token baru>), verifikasi
curl -sS "$CP_API/api/targets" -H "Authorization: Bearer $OP_TOKEN_BARU" > /dev/null && echo ok

# 3. cabut token lama
sqlite3 "$CP_DB" "SELECT id, name, role, created_at, last_used_at, revoked_at FROM api_tokens;"
sudo -u controlplane python3 -m controlplane.cli token revoke --id <ID_TOKEN_LAMA>
# revoke id=<ID>: ok
```

Catatan:
- `revoke` mengisi `last_used_at` bila masih NULL (dipaksa CHECK DB), jadi token yang belum pernah dipakai tetap bisa dicabut.
- Setelah dicabut, request berikutnya menerima `401 unauthorized` seketika (diverifikasi `tests/test_m2_auth_api.py::test_401_token_dicabut`).
- `CP_WORKER_TOKEN` di `$CP_ENV` dipakai proses anak saat spawn; setelah memutarnya, jalankan ulang `systemctl restart controlplane-orchestrator` agar spawn berikutnya memakai token baru. Token lama worker yang dicabut membuat agent gagal `401` → exit 30.
- Jangan menempelkan token ke shell history: gunakan `read -rsp`.

---

## 7. Pemangkasan data (prune)

```bash
sudo -u controlplane python3 -m controlplane.cli prune --dry-run   # hitung saja
sudo -u controlplane python3 -m controlplane.cli prune
```

Aturan (Q12, `03-database-schema.md` §6):

- `pipeline_events` > 30 hari, **kecuali** `severity IN ('error','critical')`;
- `usage_counters` > 90 hari;
- transkrip (`agent_messages`, `tool_invocations`) untuk run selesai > 30 hari, **kecuali** run pada target yang punya finding `valid`/`submitted`.

**Yang akan Anda lihat:** `pipeline_events` punya trigger DB append-only. DELETE ditolak meski `prune` memintanya. Output berbunyi:

```
prune: pipeline_events kandidat=N dihapus=0
prune: pipeline_events DELETE DITOLAK trigger append-only (pipeline_events is append-only); event dibiarkan utuh (aturan keras #8)
```

Ini **bukan** kegagalan dan bukan alasan mematikan trigger. Aturan keras #8 melarang melonggarkan append-only (`DROP TRIGGER`, `PRAGMA writable_schema`). Konsekuensi yang disadari: tabel event tumbuh tanpa batas atas; jadwalkan pemantauan ukuran DB dan pindahkan arsip lewat backup, bukan dengan menghapus. Bila kebijakan retensi event harus ditegakkan, itu keputusan produk (dan perubahan skema bermigrasi), bukan operasi manual.

Pantau ukuran:

```bash
ls -lh "$CP_DB" "$CP_DB"-wal
du -sh /srv/control/data/backups
```

---

## 8. Ganti konfigurasi tanpa menyentuh DB

Seluruh perilaku dibaca dari env (`CP_*`) di `$CP_ENV`. Contoh:

```ini
# /etc/controlplane/controlplane.env  -- mode 0600, owner controlplane
CP_DB_PATH=/srv/control/data/control.db
CP_SECRETS_DIR=/srv/control/secrets
CP_PORT=8791
CP_BIND=127.0.0.1
CP_MAX_WORKERS=2
CP_TICK_S=5
CP_HEARTBEAT_TIMEOUT_S=900
CP_KILL_GRACE_S=5
CP_GATE_TIMEOUT_S=600
CP_TOOLBIN_DIR=/usr/local/bin
CP_API_URL=http://127.0.0.1:8791
CP_WORKER_TOKEN=<token role=worker>     # nilai nyata hanya di berkas ini, bukan di repo
CP_LOG_LEVEL=INFO
```

```bash
sudo systemctl restart controlplane-api controlplane-orchestrator
sudo systemctl show controlplane-orchestrator -p Environment --no-pager   # jangan tampilkan ke layar bersama
```

Jangan menempelkan `$CP_ENV` ke tiket/chat: berkas itu memuat `CP_WORKER_TOKEN`.

---

## 9. Checklist insiden singkat

1. `curl /healthz` → status, orchestrator, workers.
2. `journalctl -u controlplane-orchestrator -n 100 --no-pager`.
3. `pipeline_events` 20 terakhir, utamakan `severity IN ('error','critical')`.
4. Tentukan: provider, runaway, atau orchestrator crash.
5. Hentikan pendarahan: `scheduler_status=paused` → `runs/{id}/stop` → (bila perlu) kill switch + stop per run.
6. Perbaiki akar masalah (provider/gateway, konfigurasi).
7. Kembalikan: `scheduler_status=active`; verifikasi `worker_runs running = 0` untuk yang dihentikan dan tidak ada proses yatim.
8. Catat kejadian (event + catatan operator); jangan menyimpan rahasia di catatan.

---

## 10. Wizard "Cari Target" 504/500 (N41, 2026-12-02)

Gejala: wizard di `/#/targets` berhenti dengan "Permintaan gagal (504)" atau import kandidat balas 500.

Akar: `POST /api/targets/discover` sinkron (ingest feed + probe serial + LLM triage) melebihi `proxy_read_timeout` nginx default 60s; import yang menarik intel on-demand (`fetch_intel`, timeout 30s per URL) gagal dilempar sebagai 500 mentah.

Status sejak N41:
- Probe triage paralel 6 worker (`PROBE_PARALLEL_WORKERS` di `orchestrator/discovery.py`) — 12 kandidat ~50s worst case, bukan 300s.
- Import dengan intel gagal → **502 `intel_fetch_failed`** + rollback; kandidat bisa di-retry (409 bila memang sudah diimport).
- Contoh nginx dengan timeout longgar: `deploy/nginx-controlplane.conf.example` (`180s` untuk `/api/targets/discover`, `90s` untuk `/api/targets/candidates/`, `3600s` untuk `/ws`).

Tindakan operator:
```bash
# pasang/refresh konfigurasi nginx (sekali) lalu:
sudo nginx -t && sudo systemctl reload nginx
# bila LLM triage skip (event: llm_skipped provider_error:503):
#   cek provider di Settings → Test provider; perbaiki base_url/api_key_ref sebelum jalankan wizard.
```

