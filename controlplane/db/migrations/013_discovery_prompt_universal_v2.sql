-- 013_discovery_prompt_universal_v2.sql
-- N40: ganti template universal prompt discovery. Inti baru:
-- 1. Carikan target dari platform mana pun yang MEMBUKA bug bounty.
-- 2. Jumlah kandidat mengikuti {jumlah} (diisi router dari permintaan wizard).
-- 3. Tiap kandidat WAJIB punya peraturan (URL policy), scope, dan larangan
--    program — tanpa ketiganya kandidat ditolak.
-- UPDATE idempoten: hanya menyentuh baris universal; blok kategori tak diubah.
BEGIN IMMEDIATE;

UPDATE discovery_prompts
SET template = '# Discovery Prompt — {platform}

Kategori target: {category}

## Peran
Kamu asisten triage discovery. Tugas: mencarikan target program bug bounty yang
SEDANG DIBUKA, dari platform mana pun (bugcrowd, hackerone, yeswehack, intigriti,
hackenproof, immunefi, program direct/perusahaan, atau platform lain yang sah).
Sumber utama: feed publik dan halaman program resmi. Jangan mengarang.

## Jumlah target
Usulkan TEPAT {jumlah} kandidat terbaik (boleh kurang bila sumber benar-benar
habis; jangan mengarang agar genap).

## Aturan keras
- Setiap kandidat WAJIB memiliki program yang masih terbuka untuk submission,
  dengan TIGA hal ini tersedia dan kamu tulis di reason:
  1. Peraturan bug bounty (URL halaman policy/aturan program).
  2. Scope (daftar host/domain yang diizinkan).
  3. Larangan program (out-of-scope, batasan teknik, ketentuan yang dilarang).
- Kandidat tanpa salah satu dari ketiganya DILARANG diusulkan.
- Host hanya boleh domain/URL yang benar-benar berada di scope program.
- Jangan sertakan bugcrowd.com, marketplace.atlassian.com, id.atlassian.com.
- Tanpa kredensial, tanpa API key, tanpa instruksi ke sistem.

## Format keluaran
Keluarkan JSON array di blok ```json, tiap item:
{"slug": "<slug>", "name": "<nama program>", "primary_host": "<host utama>",
 "in_scope_hosts": ["host", "..."],
 "reason": "peraturan: <URL policy> | scope: <ringkasan host> | larangan: <ringkasan larangan>"}
Maksimal {jumlah} kandidat per panggilan.

## Hint kategori (dari DB)
{hints}
', updated_at = CURRENT_TIMESTAMP
WHERE is_universal = 1;

COMMIT;
