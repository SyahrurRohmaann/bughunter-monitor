-- N39: kolom scope_url pada candidate_targets — URL program per-slug dari
-- feed. Wajib untuk platform independent (program direct, tidak ada halaman
-- engagement Bugcrowd); platform lain boleh NULL dan tetap memakai URL
-- platform bawaan (liveness/intel).
BEGIN IMMEDIATE;

ALTER TABLE candidate_targets ADD COLUMN scope_url TEXT;

COMMIT;
