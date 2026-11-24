import re, sqlite3, sys, pathlib

try:
    import yaml
except ImportError:
    yaml = None

ok = True

def check(name, cond, detail=""):
    global ok
    print(("PASS" if cond else "FAIL"), name, detail)
    ok = ok and bool(cond)

# 1. openapi parse
spec = None
if yaml:
    spec = yaml.safe_load(pathlib.Path("docs/openapi.yaml").read_text(encoding="utf-8"))
    check("yaml parse", spec is not None)

    # 2. Platform enum md vs yaml
    md = pathlib.Path("docs/03-database-schema.md").read_text(encoding="utf-8")
    m = re.search(r"platform TEXT NOT NULL CHECK \(platform IN \(([^)]*)\)\)", md)
    md_enum = [v.strip().strip("'") for v in m.group(1).split(",")]
    y_enum = spec["components"]["schemas"]["Platform"]["enum"]
    check("platform enum md==yaml", md_enum == y_enum, f"md={md_enum} yaml={y_enum}")
    check("platform enum 7 nilai", len(y_enum) == 7, f"n={len(y_enum)}")
    check("typo bugbcrowd gone", "bugbcrowd" not in pathlib.Path("docs/openapi.yaml").read_text(encoding="utf-8"))

    # 3. paths md<->yaml
    spec_md = pathlib.Path("docs/04-api-spec.md").read_text(encoding="utf-8")
    yaml_paths = set(spec["paths"].keys())
    md_paths = set(re.findall(r"(/api/[A-Za-z0-9_\-/{}.]*)|(/healthz)|(/ws)", spec_md))
    md_paths = {p for tup in md_paths for p in tup if p}
    missing_in_md = yaml_paths - md_paths
    check("yaml paths all in md", not missing_in_md, f"missing={sorted(missing_in_md)}")
    ops = sum(len([k for k in v if k in ("get", "post", "put", "patch", "delete")]) for v in spec["paths"].values())
    check("ops count == 25", ops == 25, f"ops={ops}")
    check("paths count == 21", len(yaml_paths) == 21, f"paths={len(yaml_paths)}")

    # 4. healthz public
    hz = spec["paths"].get("/healthz", {}).get("get", {})
    sec = hz.get("security", None)
    check("healthz public", sec in (None, []), f"security={sec}")

    # 5. event_type registry md vs yaml
    ev_schema = spec["components"]["schemas"].get("Event", {})
    ev_enum = ev_schema.get("properties", {}).get("event_type", {}).get("enum")
    if ev_enum is None:
        for name, sch in spec["components"]["schemas"].items():
            if "event_type" in str(sch)[:2000]:
                ev_enum = sch.get("properties", {}).get("event_type", {}).get("enum")
                if ev_enum:
                    break
    if ev_enum:
        md_missing = [e for e in ev_enum if e not in spec_md]
        check("event_type 16 in md", not md_missing and len(ev_enum) == 16, f"missing={md_missing} n={len(ev_enum)}")
    else:
        check("event_type enum found in yaml", False)

# 6. sqlite uji coba 001 + 002
con = sqlite3.connect(":memory:")
con.executescript(pathlib.Path("controlplane/db/migrations/001_init.sql").read_text(encoding="utf-8"))
con.execute(
    "INSERT INTO targets (id, program_name, platform, asset_type, primary_host, in_scope_hosts) "
    "VALUES ('acme','ACME','hackerone','web','acme.com','[\"acme.com\"]')"
)
con.executescript(pathlib.Path("controlplane/db/migrations/002_add_platforms.sql").read_text(encoding="utf-8"))
con.execute(
    "INSERT INTO targets (id, program_name, platform, asset_type, primary_host, in_scope_hosts) "
    "VALUES ('foo','Foo','yeswehack','web','foo.com','[\"foo.com\"]')"
)
rows = con.execute("SELECT id, platform FROM targets").fetchall()
check("002 preserves data + new platform", ("acme", "hackerone") in rows and ("foo", "yeswehack") in rows, f"rows={rows}")
vers = [r[0] for r in con.execute("SELECT version FROM schema_migrations ORDER BY version").fetchall()]
check("schema_migrations [1,2]", vers == [1, 2], f"versions={vers}")
try:
    con.execute(
        "INSERT INTO targets (id, program_name, platform, asset_type, primary_host, in_scope_hosts) "
        "VALUES ('bad','Bad','weird','web','x.com','[]')"
    )
    check("CHECK menolak platform unknown", False)
except sqlite3.IntegrityError:
    check("CHECK menolak platform unknown", True)
# idempoten: jalankan 002 lagi harus gagal gracefully (INSERT OR IGNORE version) atau minimal tidak merusak
try:
    con.executescript(pathlib.Path("controlplane/db/migrations/002_add_platforms.sql").read_text(encoding="utf-8"))
    n = con.execute("SELECT COUNT(*) FROM targets").fetchone()[0]
    check("002 re-run tidak hilangkan data", n == 2, f"n={n}")
except Exception as e:
    check("002 re-run aman", False, str(e))
con.close()

print("ALL OK" if ok else "FAILED")
sys.exit(0 if ok else 1)
