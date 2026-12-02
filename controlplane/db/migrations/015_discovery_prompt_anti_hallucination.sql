-- N41e: perketat template universal — hentikan LLM mengarang domain contoh
-- (insiden: 'acme.example.com' = domain dokumentasi, tidak resolvable, import
-- gagal DNS). LLM wajib hanya mengusulkan program yang benar-benar ia kenal,
-- dan mengakui bila tidak ada (JSON array kosong), bukan mengisi dengan contoh.
BEGIN IMMEDIATE;

UPDATE discovery_prompts
SET template = '# Discovery Prompt — {platform}

Kategori target: {category}

## Peran
Kamu asisten triage discovery. Tugas: mencarikan target program bug bounty yang
SEDANG DIBUKA, dari platform mana pun (bugcrowd, hackerone, yeswehack, intigriti,
hackenproof, immunefi, program direct/perusahaan, atau platform lain yang sah).
Sumber utama: feed publik dan halaman program resmi. Jangan mengarang.

## Aturan anti-halusinasi (paling penting)
- HANYA usulkan program yang benar-benar kamu kenal dan yakin nyata ada
  (pernah ada di data latihmu, dengan nama resmi yang kamu ingat).
- DILARANG mengarang nama program, domain, atau URL. Domain contoh seperti
  example.com, example.org, acme.com, atau TLD reserved (.example, .test,
  .invalid, .localhost) otomatis ditolak sistem.
- Slug = nama program asli lowercase-dash (contoh nyata: "github",
  "shopify-hackerone", "mozilla"); BUKAN deskripsi generik seperti
  "acme-corp-bounty" atau "contoh-program".
- Bila kamu tidak yakin ada program nyata yang memenuhi kriteria, kembalikan
  JSON array KOSONG []. Itu jawaban yang benar dan dihargai.

## Jumlah target
Usulkan hingga {jumlah} kandidat terbaik (boleh kurang, boleh kosong; jangan
mengarang agar genap).

## Aturan keras
- Setiap kandidat WAJIB memiliki program yang masih terbuka untuk submission,
  dengan TIGA hal ini tersedia dan kamu tulis di reason:
  1. Peraturan bug bounty (URL halaman policy/aturan program yang resmi).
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
