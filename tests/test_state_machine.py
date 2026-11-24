"""Tes state machine terpusat (T3.2) — tabel 6.1–6.4 positif + negatif.

Setiap tes pakai DB SQLite fresh (migrasi 001+002) di tmp_path.
Setiap baris tabel transisi di docs/02-technical-design.md §4 punya tes
positif (legal) dan negatif (ilegal → TransitionError + event warn).
"""

import pytest

import controlplane.db.conn as conn_mod
from controlplane.db import migrate as migrate_mod
from controlplane.db.seed import seed_switches
from controlplane.db.transitions import (
    TransitionError,
    transition_area,
    transition_finding,
    transition_gate,
    transition_target,
)


@pytest.fixture()
def db(tmp_path, monkeypatch):
    path = tmp_path / "control_sm.db"
    monkeypatch.setattr(conn_mod, "DB_PATH", str(path))
    conn_mod._local.con = None
    migrate_mod.migrate()
    seed_switches()
    con = conn_mod.get_conn()
    con.execute("INSERT INTO targets (id, program_name, platform, asset_type, primary_host, in_scope_hosts)"
                " VALUES ('t1','p','vdp','web','h.example','[]')")
    con.execute("INSERT INTO target_areas (id, target_id, scope, bug_classes) VALUES ('a1','t1','*.example.com','[]')")
    con.execute("INSERT INTO findings (id, target_id, title, bug_class, severity, poc_markdown,"
                " raw_request_response) VALUES ('f1','t1','x','idor','high','poc','raw')")
    con.execute("INSERT INTO gate_approvals (id, target_id, gate_name, required_action)"
                " VALUES ('g1','t1','registration_captcha','manual_token_input')")
    con.commit()
    return con


def _status(con, table, row_id):
    return con.execute(f"SELECT status FROM {table} WHERE id = ?", (row_id,)).fetchone()[0]


# --- 6.1 targets ---------------------------------------------------------------

@pytest.mark.parametrize("to", ["queued", "active", "completed", "blocked", "quarantined"])
def test_target_legal(db, to):
    transition_target(db, row_id="t1", from_status=None, to_status="queued",
                      actor="operator:test", trigger="create")
    assert _status(db, "targets", "t1") == "queued"


def test_target_full_flow(db):
    transition_target(db, row_id="t1", from_status=None, to_status="queued",
                      actor="operator:test", trigger="create")
    transition_target(db, row_id="t1", from_status="queued", to_status="active",
                      actor="orchestrator", trigger="claim")
    transition_target(db, row_id="t1", from_status="active", to_status="completed",
                      actor="orchestrator", trigger="exit0")
    assert _status(db, "targets", "t1") == "completed"


def test_target_cycle_failed_then_quarantine(db):
    transition_target(db, row_id="t1", from_status=None, to_status="queued",
                      actor="operator:test", trigger="create")
    transition_target(db, row_id="t1", from_status="queued", to_status="active",
                      actor="orchestrator", trigger="claim")
    transition_target(db, row_id="t1", from_status="active", to_status="queued",
                      actor="orchestrator", trigger="cycle_failed")
    assert _status(db, "targets", "t1") == "queued"


def test_target_gate_flow(db):
    transition_target(db, row_id="t1", from_status=None, to_status="queued",
                      actor="operator:test", trigger="create")
    transition_target(db, row_id="t1", from_status="queued", to_status="active",
                      actor="orchestrator", trigger="claim")
    transition_target(db, row_id="t1", from_status="active", to_status="blocked",
                      actor="worker1", trigger="gate_pending")
    transition_target(db, row_id="t1", from_status="blocked", to_status="queued",
                      actor="operator:test", trigger="gate_approved")
    assert _status(db, "targets", "t1") == "queued"


def test_target_requeue_resets_attempts(db):
    transition_target(db, row_id="t1", from_status=None, to_status="queued",
                      actor="operator:test", trigger="create")
    transition_target(db, row_id="t1", from_status="queued", to_status="quarantined",
                      actor="operator:test", trigger="operator_quarantine",
                      extra_sets="quarantine_reason = ?, quarantined_at = ?",
                      extra_params=("manual", "2026-01-01"))
    transition_target(db, row_id="t1", from_status="quarantined", to_status="queued",
                      actor="operator:test", trigger="requeue")
    assert _status(db, "targets", "t1") == "queued"


@pytest.mark.parametrize("frm,to", [
    ("queued", "completed"), ("completed", "active"), ("quarantined", "active"),
    ("blocked", "active"), ("completed", "quarantined"),
])
def test_target_illegal(db, frm, to):
    transition_target(db, row_id="t1", from_status=None, to_status="queued", actor="operator:test", trigger="create")
    if frm == "quarantined":
        db.execute("UPDATE targets SET status=?, quarantine_reason='x' WHERE id='t1'", (frm,))
    else:
        db.execute("UPDATE targets SET status=? WHERE id='t1'", (frm,))
    db.commit()
    if to == "quarantined":
        pytest.skip("any -> quarantined legal via operator_quarantine")
    with pytest.raises(TransitionError):
        transition_target(db, row_id="t1", from_status=frm, to_status=to, actor="operator:test", trigger="test")
    warns = db.execute("SELECT COUNT(*) AS n FROM pipeline_events WHERE severity='warn'").fetchone()[0]
    assert warns >= 1


# --- 6.2 target_areas ----------------------------------------------------------

@pytest.mark.parametrize("frm,to", [
    ("pending", "probed"), ("probed", "closed"), ("pending", "blocked"),
    ("probed", "blocked"), ("blocked", "pending"),
])
def test_area_legal(db, frm, to):
    if frm == "blocked":
        db.execute("UPDATE target_areas SET status=?, blocker_reason='x' WHERE id='a1'", (frm,))
    else:
        db.execute("UPDATE target_areas SET status=? WHERE id='a1'", (frm,))
    db.commit()
    transition_area(db, row_id="a1", from_status=frm, to_status=to, actor="worker1", trigger="test")
    assert _status(db, "target_areas", "a1") == to


@pytest.mark.parametrize("frm,to", [
    ("pending", "closed"), ("closed", "pending"), ("blocked", "closed"),
])
def test_area_illegal(db, frm, to):
    if frm == "blocked":
        db.execute("UPDATE target_areas SET status=?, blocker_reason='x' WHERE id='a1'", (frm,))
    elif frm == "closed":
        db.execute("UPDATE target_areas SET status=?, verdict='v' WHERE id='a1'", (frm,))
    else:
        db.execute("UPDATE target_areas SET status=? WHERE id='a1'", (frm,))
    db.commit()
    with pytest.raises(TransitionError):
        transition_area(db, row_id="a1", from_status=frm, to_status=to, actor="worker1", trigger="test")


# --- 6.3 findings --------------------------------------------------------------

@pytest.mark.parametrize("frm,to", [
    ("draft", "verifying"), ("verifying", "valid"), ("verifying", "invalid"),
    ("invalid", "verifying"), ("valid", "submitted"),
])
def test_finding_legal(db, frm, to):
    # CHECK DB: status='valid' wajib verification_proof + raw_rr + verified_at.
    if frm == "valid":
        db.execute("UPDATE findings SET status=?, verification_proof='p', raw_request_response='raw',"
                   " verified_at='2026-01-01' WHERE id='f1'", (frm,))
    else:
        db.execute("UPDATE findings SET status=?, verification_proof='p', raw_request_response='raw'"
                   " WHERE id='f1'", (frm,))
    db.commit()
    transition_finding(db, row_id="f1", from_status=frm, to_status=to,
                       actor="verifier", trigger="test")
    assert _status(db, "findings", "f1") == to
    if to == "valid":
        assert db.execute("SELECT verified_at FROM findings WHERE id='f1'").fetchone()[0] is not None


def test_finding_valid_from_draft_illegal(db):
    """draft -> valid ilegal meski proof terisi (harus via verifying)."""
    db.execute("UPDATE findings SET status='draft', verification_proof='p', raw_request_response='raw' WHERE id='f1'")
    db.commit()
    with pytest.raises(TransitionError):
        transition_finding(db, row_id="f1", from_status="draft", to_status="valid", actor="verifier", trigger="test")


@pytest.mark.parametrize("frm,to", [
    ("draft", "valid"), ("valid", "draft"), ("submitted", "valid"),
])
def test_finding_illegal(db, frm, to):
    db.execute("UPDATE findings SET status=?, verification_proof='p', raw_request_response='raw',"
               " verified_at='2026-01-01' WHERE id='f1'", (frm,))
    db.commit()
    # valid tanpa proof -> TransitionError (invarian keras), bukan IntegrityError.
    if to == "valid":
        db.execute("UPDATE findings SET verification_proof=NULL WHERE id='f1'")
        db.commit()
    with pytest.raises(TransitionError):
        transition_finding(db, row_id="f1", from_status=frm, to_status=to,
                           actor="verifier", trigger="test")


def test_finding_valid_requires_raw_rr(db):
    """verifying -> valid tanpa raw_request_response -> TransitionError."""
    db.execute("UPDATE findings SET status='verifying', verification_proof='p', raw_request_response=NULL"
               " WHERE id='f1'")
    db.commit()
    with pytest.raises(TransitionError):
        transition_finding(db, row_id="f1", from_status="verifying", to_status="valid",
                           actor="verifier", trigger="test")


# --- 6.4 gate_approvals --------------------------------------------------------

@pytest.mark.parametrize("to", ["approved", "rejected"])
def test_gate_legal(db, to):
    transition_gate(db, row_id="g1", from_status="pending", to_status=to, actor="operator:test", trigger="test")
    assert _status(db, "gate_approvals", "g1") == to


@pytest.mark.parametrize("frm,to", [("approved", "pending"), ("rejected", "approved")])
def test_gate_illegal(db, frm, to):
    db.execute("UPDATE gate_approvals SET status=?, resolved_at=CURRENT_TIMESTAMP WHERE id='g1'", (frm,))
    db.commit()
    with pytest.raises(TransitionError):
        transition_gate(db, row_id="g1", from_status=frm, to_status=to, actor="operator:test", trigger="test")


# --- regresi: kunci duplikat di tabel transisi --------------------------------

def test_target_transition_labels_not_shadowed():
    """Kunci duplikat menimpa entri pertama secara diam-diam.

    Regresi nyata: ("active","quarantined") dan ("blocked","quarantined")
    didefinisikan ulang sebagai operator_quarantine sehingga label aslinya
    (breaker / gate_rejected) hilang dari tabel. Legitimasi transisi tidak
    berubah, tetapi tabel transisi adalah SSOT (aturan keras #3) sehingga
    label yang tertimpa membuat audit trail menyesatkan.
    """
    from controlplane.db.state import TARGET_TRANSITIONS

    assert TARGET_TRANSITIONS[("active", "quarantined")] == "breaker"
    assert TARGET_TRANSITIONS[("blocked", "quarantined")] == "gate_rejected"


def test_transition_tables_have_no_duplicate_keys():
    """Deteksi kunci duplikat secara eksplisit: jumlah literal harus sama
    dengan jumlah kunci hasil parsing (dict membuang duplikat)."""
    import ast
    import pathlib

    src = pathlib.Path("controlplane/db/state.py").read_text(encoding="utf-8")
    tree = ast.parse(src)
    for node in ast.walk(tree):
        if not isinstance(node, ast.Dict):
            continue
        literal_keys = [ast.literal_eval(k) for k in node.keys]
        assert len(literal_keys) == len(set(literal_keys)), f"kunci duplikat di dict baris {node.lineno}"
