# 00 — Open Questions

Pertanyaan yang belum terjawab. Format: ID · pertanyaan · dokumen/section yang bergantung · dampak bila tidak terjawab · cara menutup.

Tag: `[OPEN]` = belum diketahui. `[DECISION]` = sudah diputus (lihat `00-decision-log.md`).

---

## OQ-1 — Isi prompt awal worker & skill set Hermes (sisa Q3)

- **Status:** 🟢 **DITUTUP 2026-11-24** (keputusan pengguna saat orkestrasi M4–M8; dicatat di `00-decision-log.md` F-15).
- **Pertanyaan:** Prompt awal apa yang diberikan ke `hermes chat --query-file ...`? Skill set (`-s`) apa saja yang diaktifkan per jenis target?
- **Keputusan sementara `[DECISION]`:** CP memilik file `controlplane/orchestrator/worker_prompt.md` (template dengan placeholder `{target}`, `{scope}`, `{areas}`). Isi template = dokumen kerja, bukan rahasia; versi final menunggu calibrasi cycle pertama.
- **Temuan 2026-11-24 (pengguna):** sumber tunggal template = heredoc di `scripts/worker_dispatch.sh:404-405` (file prompt `$COORD/prompt_${SLUG}.md` ditulis per siklus); substitusi placeholder `@SLUG@, @MODEL@, @COORD@, @SCRIPTS@, @PROGRAM@, @IDENTITY_PASSWORD@, @PUBLIC_DUP_NOTE@` via Python (`:1717`); guard berhenti bila ada placeholder tersisa "ERROR: placeholder left unsubstituted" (`:1732`); eksekusi `hermes -p worker1 chat --query-file "$PROMPT_FILE" --oneshot &` (`:1882`). File ter-render: `cache/scratch/coordination/prompt_<slug>.md`; arsip historis: `attachment/prompt_archive/prompt_<slug>.md`.
- **Bergantung padanya:** kualitas audit M4/M5; tidak memblokir penulisan dokumen.
- **Cara menutup:** jalankan 1 cycle di target uji internal, bandingkan output dengan `profiles/joni/memories/MEMORY.md` (standar submission sudah ada di sana), lalu freeze template.

## OQ-2 — Cutover dari sistem lama (monitor-hub + targets.json)

- **Pertanyaan:** Kapan `monitor-hub` (port 8790, V-04) dimatikan dan bagaimana migrasi `coordination/targets.json` + `Submission/*` ke `control.db`?
- **Bergantung padanya:** M8; tidak memblokir M1–M7.
- **Dampak bila terbuka:** dua sistem berjalan paralel lebih lama dari perlu; risiko double-run.
- **Cara menutup:** pengguna menentukan tanggal cutover; sebelumnya CP wajib read-only terhadap folder lama (satu arah: impor, bukan tulis).

## OQ-3 — Batas rate limit numerik

- **Pertanyaan:** `GET /api/usage` mengeluarkan field `limit?` — nilai limit aktual gateway 9router belum ada; Q7 diputus sumber = laporan worker (`--usage-file`, D-11).
- **Bergantung padanya:** `docs/04-api-spec.md` (field `limit` opsional), header dashboard.
- **Dampak:** field tetap opsional; dashboard menampilkan tanpa limit bila null.
- **Cara menutup:** bila gateway menyediakan API usage, ganti sumber data dan isi `limit`.

## OQ-4 — Identitas worker vs profil Hermes

- **Pertanyaan:** CP men-spawn worker dengan profil Hermes mana? `worker1` saat ini isinya salinan persona `joni` (V-14), `ahmed` masih template generik.
- **Bergantung padanya:** M4 spawn (D-10), pemisahan audit trail `agent_id`, quarantina per identitas.
- **Keputusan final:** Satu profil per peran — `worker1` untuk worker, `ahmed` untuk verifier. Identitas audit CP memakai env `CP_AGENT_ID`, **bukan** nama profil. `spawn.py` menerima profil dari `CP_WORKER_PROFILE` (default `worker1`) dan `CP_VERIFIER_PROFILE` (default `ahmed`); profil hanya diteruskan ke perintah Hermes, tidak pernah disimpan ke `agent_id`.
- **Cara menutup:** ✅ tertutup — pekerjaan M4 tidak lagi memblokir.

## OQ-5 — Rotasi kredensial dashboard Hermes

- **Asal:** temuan V-10 (kredensial basic-auth tercetak di sesi ini).
- **Tindakan:** rotasi `HERMES_DASHBOARD_BASIC_AUTH_PASSWORD` + `..._SECRET` di `docker-compose.yml`, restart container. Bukan pekerjaan dokumen, tapi wajib sebelum M8 dinyatakan selesai.

---

## Pertanyaan yang SUDAH tertutup (arsip)

- Q1 React/Vite · Q2 `MAX_WORKERS=2` · Q4 worker via `POST /areas` · Q5 single operator localhost + reverse proxy · Q6 verifier replay deterministik (profil `ahmed`) · Q7 usage dari event worker + `--usage-file` · Q8 `secret_ref` file `0600` · Q9 `completed` dilarang bila ada area `blocked` · Q10 gate rejected → karantina · Q11 `submitted` penanda manual · Q12 retensi per ADD-v1.1 Bagian 5 · Q13 systemd + SQLite >= 3.35 · Q14 skala per ADD-v1.1 Bagian 11 · Q15 bahasa Indonesia · Q16 wrapper + validator scope · Q17 1 developer + AI agent · Q18 exit code 0/10/20/30 dapat diimplementasikan.
- Q3 (kontrak perintah Hermes) tertutup via verifikasi VPS (D-10); sisa isi prompt = OQ-1.
- Protokol worker↔controller, command channel, approval timeout, taxonomy event: tertutup dari verifikasi VPS (D-12 s/d D-15, V-11 s/d V-13).

Detail tiap keputusan: `docs/00-decision-log.md`.
