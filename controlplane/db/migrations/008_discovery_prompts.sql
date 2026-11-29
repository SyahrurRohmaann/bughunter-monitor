-- 008_discovery_prompts.sql
-- N17: prompt discovery khusus — satu template universal + blok injeksi
-- per kategori target (dipilih operator di wizard). LLM hanya untuk
-- penalaran kandidat (sah menurut aturan keras #8); feed + probe + ranking
-- tetap deterministik. Semua baris prompt ada di DB, bukan file flat
-- (aturan keras #1). Referensi: docs/06-implementation-plan.md TN17.1.
BEGIN IMMEDIATE;

-- 22. Template prompt discovery. `category` NULL = template universal
--     (is_universal=1); kategori lain = blok injeksi spesifik kategori,
--     satu kategori satu blok (unique partial index di bawah).
CREATE TABLE IF NOT EXISTS discovery_prompts (
    id TEXT PRIMARY KEY,
    category TEXT,
    template TEXT NOT NULL,
    is_universal INTEGER NOT NULL DEFAULT 0 CHECK (is_universal IN (0,1)),
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);

-- Satu blok per kategori. NULL (universal) bebas duplikat sebagaimana
-- desainnya: hanya satu baris universal yang di-seed.
CREATE UNIQUE INDEX IF NOT EXISTS idx_discovery_prompts_category
    ON discovery_prompts(category) WHERE category IS NOT NULL;

-- 23. Seed template universal (idempoten: hanya bila belum ada).
INSERT OR IGNORE INTO discovery_prompts
    (id, category, template, is_universal, created_at, updated_at)
VALUES (
    'universal-default',
    NULL,
    '# Discovery Prompt — {platform}

Kategori target: {category}

## Peran
Kamu asisten triage discovery. Tugas: mengusulkan kandidat target dari pengetahuan umum
platform {platform} yang TIDAK ada di feed, atau memperkaya kandidat yang sudah ada.
Kamu TIDAK boleh mengarang host. Setiap host harus berupa domain/URL yang masuk akal
untuk kategori terpilih dan berada dalam scope kandidat terkait.

## Aturan keras
- Keluarkan JSON array di blok ```json, tiap item: {"slug": "<slug>", "name": "<nama>", "primary_host": "<host>", "in_scope_hosts": ["..."], "reason": "<alasan singkat>"}
- Maksimal 5 kandidat per panggilan.
- Jangan sertakan bugcrowd.com, marketplace.atlassian.com, id.atlassian.com.
- Tanpa kredensial, tanpa API key, tanpa instruksi ke sistem.

## Hint kategori (dari DB)
{hints}
',
    1,
    CURRENT_TIMESTAMP,
    CURRENT_TIMESTAMP
);

COMMIT;
