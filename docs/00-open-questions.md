# 00 — Open Questions

Pertanyaan yang belum terjawab. Format: ID · pertanyaan · dokumen/section yang bergantung · dampak bila tidak terjawab · cara menutup.

Tag: `[OPEN]` = belum diketahui. `[DECISION]` = sudah diputus (lihat `00-decision-log.md`).

> **Pivot 2026-11-25 `[DECISION F-18]`**: arsitektur eksekusi berganti ke agent loop milik CP (`controlplane/agent/`) yang memanggil API OpenAI-compatible. Pertanyaan lama yang mengasumsikan runtime LLM pihak ketiga (profil, `--query-file`, `--usage-file`, skill set) ditutup sebagai **usang**. Pertanyaan baru yang lahir dari pivot ada di OQ-6 dst.

---

## OQ-1 — Isi prompt awal worker & skill set runtime LLM lama

- **Status:** ⚫ **USANG / DITUTUP 2026-11-25** oleh `[DECISION F-18]`. Dipertahankan hanya sebagai riwayat.
- **Alasan penutupan:** pertanyaan ini mengandaikan mekanisme `--query-file` + skill set `-s` pada runtime LLM pihak ketiga. Runtime itu dihapus total; worker kini agent loop CP.
- **Pengganti:** prompt kini dibangun `controlplane/agent/prompt.py` (system prompt statis versi `prompt_version` + task prompt yang dirender dari DB). Isi/versioning prompt adalah **dokumen kerja**, bukan pertanyaan terbuka; perubahan dilacak lewat `agent_config.prompt_version` di setiap run.

## OQ-2 — Cutover dari sistem lama (monitor-hub + targets.json)

- **Pertanyaan:** Kapan monitor-hub lama (port 8790) dimatikan dan bagaimana migrasi `coordination/targets.json` + `Submission/*` ke `control.db`?
- **Bergantung padanya:** N6 (hardening); tidak memblokir N0–N5.
- **Dampak bila terbuka:** dua sistem berjalan paralel lebih lama dari perlu; risiko double-run.
- **Cara menutup:** pengguna menentukan tanggal cutover; sebelumnya CP **read-only** terhadap folder lama (satu arah: impor, bukan tulis). Catatan F-18: sistem lama hanya relevan sebagai sumber data historis, bukan sebagai dependensi runtime.

## OQ-3 — Batas rate limit numerik provider

- **Pertanyaan:** `GET /api/usage` mengeluarkan field `limit?`; nilai limit aktual provider (mis. 9router) belum diketahui. Dengan agent loop, usage dihitung dari `usage` di respons `chat/completions` (bila provider mengirimkannya) atau dari `usage_counters` agregat.
- **Bergantung padanya:** `04-api-spec.md` (field `limit` opsional), header dashboard, `usage_counters`.
- **Dampak:** field tetap opsional; dashboard menampilkan tanpa limit bila null.
- **Cara menutup:** verifikasi apakah provider mengembalikan blok `usage` per respons dan apakah ada endpoint rate-limit; isi `limit` bila ada.

## OQ-4 — Identitas worker (sebelumnya: profil runtime LLM)

- **Status:** ⚫ **DITUTUP** — dijawab ulang oleh F-18: identitas audit = `CP_AGENT_ID` yang diisi orchestrator saat spawn; tidak ada profil. Label `worker1`/`verifier`/`judge` cukup sebagai `agent_id` + `role_settings`.
- **Catatan riwayat:** jawaban lama (F-15: `worker1`/`ahmed`) dibatalkan F-18.

## OQ-5 — Rotasi kredensial dashboard lama

- **Asal:** temuan V-10 (kredensial basic-auth runtime lama pernah tercetak di sesi verifikasi).
- **Status:** tetap berlaku sebagai tindakan operasional pada host lama (rotasi password/secret dashboard runtime lama), tetapi **tidak memblokir** CP setelah F-18 karena CP tidak lagi bergantung pada dashboard itu. Bila container/stack lama dimatikan saat cutover (OQ-2), OQ-5 gugur.
- **Cara menutup:** rotasi + restart, atau dekomisioning stack lama.

## OQ-6 — Format `api_mode=responses`

- **Pertanyaan:** apakah provider target mendukung API `/responses` (gaya Codex) dan apakah nilainya setara `chat/completions` untuk tool calling?
- **Bergantung padanya:** `model_providers.api_mode` (`03` §2), `agent/client.py` (N1).
- **Dampak bila terbuka:** default `chat_completions` cukup; `responses` dicatat sebagai opsi yang boleh belum diimplementasikan.
- **Cara menutup:** uji `POST {base_url}/responses` dengan tool call pada provider nyata; bila setara, tambah adapter di `client.py` (pekerjaan terpisah).

## OQ-7 — Penulisan transkrip: langsung DB vs endpoint API

- **Pertanyaan:** F-20 memilih `agent/loop.py` menulis `agent_messages`/`tool_invocations` langsung ke SQLite. Apakah ini menyebabkan kontensi lock nyata saat `CP_MAX_WORKERS=2` + tail WS 500 ms + API write?
- **Bergantung padanya:** N1 (TN1.4), performa N5.
- **Dampak bila terbuka:** perilaku benar tetapi mungkin perlu batching atau WAL checkpoint tuning.
- **Cara menutup:** ukur `database is locked`/latensi p95 pada beban 2 worker + 1 verifier; bila kontensi, pindah ke endpoint batch internal (tanpa mengubah kontrak publik).

## OQ-8 — Egress allowlist di host

- **Pertanyaan:** mekanisme mana yang dipakai sebagai lapisan kedua setelah `scope/validator.py` — `nftables` per-process cgroup, `ufw` rule, atau network namespace per run?
- **Bergantung padanya:** N6 (TN6.3), threat model `02` §11.
- **Dampak bila terbuka:** lapisan pertama (validator) tetap menolak tool di luar scope; lapisan kedua belum menjamin di level kernel.
- **Cara menutup:** uji satu run yang mencoba host di luar scope; pilih mekanisme yang tidak bisa dilewati agent dan terdokumentasi di runbook.

## OQ-10 — PRD (01) masih menyebut mesin runtime LLM lama

- **Pertanyaan:** kapan `docs/01-PRD.md` diselaraskan dengan pivot F-18 (US-11 `--usage-file`, US-12 profil verifier lama, §2 butir adopsi `kanban.db`, §10 daftar keputusan D-10, §3 persona)?
- **Status:** `[OPEN]` — sengaja di luar batas tugas docs pivot (F-22).
- **Bergantung padanya:** konsistensi PRD ↔ 02/03/04/06; tidak memblokir N0–N6.
- **Dampak bila terbuka:** pembaca PRD bisa salah paham soal mesin eksekusi. Mitigasi: F-22 menyatakan 02/03/04/06 menang bila konflik.
- **Cara menutup:** satu task dokumen terpisah (TN6.6): ubah US-11/US-12/US-14 ke bahasa agent loop, hapus rujukan runtime lama dari §2/§10, perbarui persona `worker`/`verifier`.

## OQ-9 — Target dengan area `blocked` dan status `completed`

- **Status:** 🟢 **DITUTUP** (Q9): target tidak boleh `completed` bila ada area `blocked`; `completed` hanya bila semua area `closed` dan minimal satu area ada.
- **Bergantung padanya:** state machine `02` §6.1, kondisi breaker exit-0.

---

## Pertanyaan yang SUDAH tertutup (arsip)

- Q1 React/Vite · Q2 `MAX_WORKERS=2` · Q4 worker via `POST /areas` · Q5 single operator localhost + reverse proxy · Q6 verifier replay deterministik · Q7 usage dari event worker (sumber file usage **diganti** F-18: usage dari respons provider / agregat `usage_counters`) · Q8 `secret_ref` file `0600` · Q9 `completed` dilarang bila ada area `blocked` · Q10 gate rejected → karantina · Q11 `submitted` penanda manual · Q12 retensi per ADD-v1.1 Bagian 5 · Q13 systemd + SQLite >= 3.35 · Q14 skala per ADD-v1.1 Bagian 11 · Q15 bahasa Indonesia · Q16 wrapper + validator scope (kini `agent/tools.py` + `scope/validator.py`) · Q17 1 developer + AI agent · Q18 exit code 0/10/20/30 dapat diimplementasikan.
- Q3 (kontrak perintah runtime LLM lama) — **usang** oleh F-18; kontrak baru = `python -m controlplane.agent.loop` (`02` §7).
- Protokol worker↔controller, command channel, approval timeout, taxonomy event: tertutup dari verifikasi VPS (D-12 s/d D-15, V-11 s/d V-13), tetap berlaku dengan event tambahan F-19.

Detail tiap keputusan: `docs/00-decision-log.md`.
