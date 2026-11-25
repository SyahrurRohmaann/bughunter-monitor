-- 004_verifier_tools.sql
-- N3: verifier sebagai agent loop — tambah tool khusus verifier di enum
-- `tool_invocations.tool_name` + perkuat CHECK F-23 (scope wajib untuk tool
-- berjaringan, termasuk `replay_finding`).
--
-- SQLite tidak bisa mengubah CHECK constraint via ALTER TABLE, jadi tabel
-- direbuild (pola yang sama seperti 002): create baru -> copy -> drop -> rename.
-- Aturan keras #7: perubahan skema hanya lewat file migrasi bernomor.
BEGIN IMMEDIATE;

CREATE TABLE tool_invocations_new (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    run_id TEXT NOT NULL REFERENCES worker_runs(id) ON DELETE CASCADE,
    seq INTEGER NOT NULL CHECK (seq >= 0),
    tool_name TEXT NOT NULL
        CHECK (tool_name IN ('run_tool','http_request','list_areas','report_area',
                             'report_finding','request_gate','heartbeat','finish',
                             'replay_finding','run_gates','judge_finding')),
    args TEXT NOT NULL CHECK (json_valid(args)),
    target_host TEXT,                          -- host/URL sasaran; NULL untuk tool non-jaringan
    in_scope INTEGER CHECK (in_scope IS NULL OR in_scope IN (0,1)),
                                               -- NULL = tool tidak butuh scope check;
                                               -- 1 = diperiksa & in-scope; 0 = pelanggaran (tidak dieksekusi)
    exit_code INTEGER,
    output_excerpt TEXT,                       -- dipotong (maks 8 KiB) dan diredaksi
    duration_ms INTEGER CHECK (duration_ms IS NULL OR duration_ms >= 0),
    created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
    UNIQUE (run_id, seq),
    -- bukti DB: tool di luar scope TIDAK PERNAH dieksekusi (tanpa exit code)
    CHECK (in_scope IS NULL OR in_scope = 1 OR exit_code IS NULL),
    -- tool dengan konsekuensi jaringan wajib menyebut host DAN wajib diperiksa scope.
    -- `replay_finding` masuk daftar: replay menyentuh jaringan (host dari finding
    -- tersimpan), jadi host + flag scope wajib ada. `in_scope IS NOT NULL`
    -- eksplisit karena `in_scope IN (0,1)` bernilai NULL ketika in_scope NULL,
    -- dan CHECK bernilai NULL LOLOS di SQLite (F-23, aturan keras #5).
    CHECK (tool_name NOT IN ('run_tool','http_request','replay_finding')
           OR (target_host IS NOT NULL AND in_scope IS NOT NULL AND in_scope IN (0,1)))
);
CREATE INDEX IF NOT EXISTS idx_tool_invocations_new_run ON tool_invocations_new(run_id, seq);
CREATE INDEX IF NOT EXISTS idx_tool_invocations_new_name ON tool_invocations_new(tool_name);

INSERT INTO tool_invocations_new (run_id, seq, tool_name, args, target_host, in_scope,
                                  exit_code, output_excerpt, duration_ms, created_at)
SELECT run_id, seq, tool_name, args, target_host, in_scope, exit_code,
       output_excerpt, duration_ms, created_at
FROM tool_invocations;

DROP TABLE tool_invocations;
ALTER TABLE tool_invocations_new RENAME TO tool_invocations;
CREATE INDEX IF NOT EXISTS idx_tool_invocations_run ON tool_invocations(run_id, seq);
CREATE INDEX IF NOT EXISTS idx_tool_invocations_name ON tool_invocations(tool_name);

COMMIT;
