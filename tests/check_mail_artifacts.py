"""Audit the saved mock identity, delivery records and credential at rest."""
import json
import sqlite3
import sys
import time
from contextlib import closing
from pathlib import Path

CODE = "Fixture-Only-Authentication-47"


if __name__ == "__main__":
    root = Path(sys.argv[1])
    with closing(sqlite3.connect((root / "workbench.sqlite3").as_uri() + "?mode=ro", uri=True)) as db:
        secrets = db.execute("SELECT id,encrypted FROM secret").fetchall()
        assert len(secrets) == 1 and secrets[0][0].startswith("mail-target:")
        assert CODE.encode() not in secrets[0][1]
        assert db.execute("SELECT COUNT(*) FROM batch").fetchone()[0] == 1
        counts = dict(db.execute("SELECT status,COUNT(*) FROM delivery GROUP BY status"))
        assert counts == {"review": 1, "sent": 2}, counts
        assert db.execute("SELECT COUNT(*) FROM sample_schedule").fetchone()[0] == 1
        stored = json.loads(db.execute("SELECT value FROM workspace WHERE key='replies'").fetchone()[0])
        assert any(reply["email"] == "receiver@example.test" and reply["sample"] for reply in stored)
    patterns = [CODE.encode(encoding) for encoding in ("utf-8", "utf-16-le")]
    files = [path for path in root.rglob("*") if path.is_file()]
    audited = 0
    for path in files:
        for attempt in range(20):
            try:
                contents = path.read_bytes()
                assert not any(pattern in contents for pattern in patterns), path.relative_to(root)
                audited += 1
                break
            except FileNotFoundError:
                break
            except PermissionError:
                if attempt == 19:
                    raise
                time.sleep(0.2)
    assert not (root / "session.url").exists()
    print(f"Post-exit audit: {audited} files; one protected credential; plaintext absent; two mock deliveries verified; one unsent scheduled sample.")
