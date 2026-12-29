"""Read-only adapters. The Windows package has no production paths or data."""
import re
import sqlite3
from contextlib import closing
from datetime import datetime, timezone
from pathlib import Path

from .planning import company_key, email


def skip_list(path):
    path = Path(path)
    if path.suffix.lower() == ".md":
        text = path.read_text(encoding="utf-8-sig")
        lines = [line.split("|")[1:-1] for line in text.splitlines() if line.strip().startswith("|")]
        lines = [[cell.strip() for cell in line] for line in lines]
        if not lines or "状态" not in lines[0] or not {"邮箱", "完整邮箱"}.intersection(lines[0]):
            raise ValueError("跳过名单需要包含邮箱和状态")
        header = lines[0]
        idx = header.index("完整邮箱" if "完整邮箱" in header else "邮箱")
        status = header.index("状态")
        return sorted({email(line[idx].strip().strip(chr(96))) for line in lines[1:] if len(line) == len(header) and line[status] == "跳过"})
    return sorted({email(line.strip()) for line in path.read_text(encoding="utf-8-sig").splitlines() if line.strip()})


def history_snapshot(path, *, before=None):
    filename = Path(path).resolve()
    with closing(sqlite3.connect(filename.as_uri() + "?mode=ro", uri=True, timeout=4)) as db:
        db.row_factory = sqlite3.Row
        source = db.execute("SELECT * FROM outreach" + (" WHERE attempted < ?" if before else ""),
                            (before.timestamp(),) if before else ()).fetchall()
    result = []
    for row in source:
        state = row["status"]
        if state == "bounced" and re.search(r"5\.1\.1|unknown recipient|user does not exist|no such user", row["reason"], re.I):
            state = "invalid"
        if state in {"sent", "bounced", "invalid", "unknown", "pending"}:
            result.append(dict(email=row["recipient"].lower(), company_key=company_key(row["company"]),
                               parts=[p.upper() for p in row["part"].split("|")], status=state,
                               purpose=row["purpose"], at=datetime.fromtimestamp(row["attempted"], timezone.utc).isoformat(),
                               message_id=row["message_id"]))
    return result

