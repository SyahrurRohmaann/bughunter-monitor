-- N41d: kolom policy_url pada candidate_targets — URL policy dari field
-- reason kandidat LLM ('peraturan: <URL> | ...'). Kandidat llm-triage tidak
-- punya scope_url feed; tanpa ini import mem-fallback ke halaman engagement
-- Bugcrowd yang pasti 404 (insiden 502 intel_fetch_failed 2026-12-02 20:5x).
BEGIN IMMEDIATE;

ALTER TABLE candidate_targets ADD COLUMN policy_url TEXT;

COMMIT;
