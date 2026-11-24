import re
import sqlite3

SCHEMA_MD = __import__("pathlib").Path(__file__).resolve().parents[1] / "docs" / "03-database-schema.md"


def load_ddl():
    src = SCHEMA_MD.read_text(encoding="utf-8")
    blocks = re.findall(r"```sql\n(.*?)```", src, re.S)
    ddl = "\n".join(b for b in blocks if "CREATE TABLE" in b)
    assert ddl.strip(), "no DDL block found in 03-database-schema.md"
    return ddl


def test_ddl_creates_all_tables_and_invariants():
    con = sqlite3.connect(":memory:")
    con.executescript(load_ddl())
    tables = {r[0] for r in con.execute("SELECT name FROM sqlite_master WHERE type='table'")}
    assert {"targets", "target_areas", "pipeline_events", "findings", "gate_approvals",
            "runtime_switches", "worker_runs", "api_tokens", "usage_counters",
            "schema_migrations"} <= tables

    con.execute("INSERT INTO targets (id, program_name, platform, asset_type, primary_host, in_scope_hosts)"
                " VALUES ('t1','p','vdp','web','h.example','[]')")

    con.execute("INSERT INTO pipeline_events (target_id, run_id, agent_id, event_type, severity, payload)"
                " VALUES ('t1','r1','worker1','task.started','info','{}')")
    for sql in ("UPDATE pipeline_events SET severity='warn' WHERE id=1",
                "DELETE FROM pipeline_events WHERE id=1"):
        try:
            con.execute(sql)
            raise AssertionError("append-only trigger did not fire")
        except sqlite3.IntegrityError as e:
            assert "append-only" in str(e)

    try:
        con.execute("INSERT INTO findings (id, target_id, title, bug_class, severity, status, poc_markdown,"
                    " verification_proof, raw_request_response, verified_at)"
                    " VALUES ('f1','t1','x','idor','high','valid','poc','','','2026-01-01')")
        raise AssertionError("valid without proof allowed")
    except sqlite3.IntegrityError:
        pass

    con.execute("INSERT INTO findings (id, target_id, title, bug_class, severity, status, poc_markdown,"
                " verification_proof, raw_request_response, verified_at)"
                " VALUES ('f2','t1','x','idor','high','valid','poc','proof','raw','2026-01-01')")

    con.execute("INSERT INTO gate_approvals (id, target_id, gate_name, required_action)"
                " VALUES ('g1','t1','registration_captcha','manual_token_input')")
    try:
        con.execute("INSERT INTO gate_approvals (id, target_id, gate_name, required_action)"
                    " VALUES ('g2','t1','registration_captcha','manual_token_input')")
        raise AssertionError("duplicate pending gate allowed")
    except sqlite3.IntegrityError:
        pass

    try:
        con.execute("INSERT INTO target_areas (id, target_id, scope, bug_classes, status)"
                    " VALUES ('a1','t1','*.example.com','[]','closed')")
        raise AssertionError("closed without verdict allowed")
    except sqlite3.IntegrityError:
        pass

    try:
        con.execute("UPDATE targets SET status='quarantined' WHERE id='t1'")
        raise AssertionError("quarantine without reason allowed")
    except sqlite3.IntegrityError:
        pass

    try:
        con.execute("INSERT INTO pipeline_events (target_id, agent_id, event_type, payload)"
                    " VALUES ('t1','worker1','task.started','{bad json')")
        raise AssertionError("invalid json payload allowed")
    except sqlite3.IntegrityError:
        pass

    row = con.execute("UPDATE targets SET status='active' WHERE id='t1' RETURNING id, status").fetchone()
    assert row == ("t1", "active")
    con.close()


if __name__ == "__main__":
    test_ddl_creates_all_tables_and_invariants()
    print("PASS: DDL invariants")
