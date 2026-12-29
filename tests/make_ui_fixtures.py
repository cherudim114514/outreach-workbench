"""Produce date-relative fictional offers and contacts for the UI tests."""
import json
import shutil
import sys
from datetime import datetime, timedelta
from pathlib import Path
from zoneinfo import ZoneInfo

from openpyxl import load_workbook


def make_fixtures(archive, target):
    src = archive / "交接/离线界面测试材料"
    target.mkdir(parents=True, exist_ok=True)
    zone = ZoneInfo("Asia/Shanghai")
    day = datetime.now(zone)
    demand = (day - timedelta(hours=2)).replace(microsecond=0)
    validity = (day + timedelta(days=7)).date().isoformat()
    for name in ("test-quote-017.xlsx", "regression-offers-017.xlsx"):
        book = load_workbook(src / name)
        for sheet in book:
            sheet["I2"] = validity
        book.save(target / name)
        if name.startswith("test-quote"):
            book.active["G2"] = None
            book.active["H2"] = None
            book.save(target / "missing-offer.xlsx")
        book.close()

    book = load_workbook(src / "test-contacts-017.xlsx")
    for sheet in book:
        sheet["F2"] = demand.date().isoformat()
    book.worksheets[1]["E2"] = demand.replace(tzinfo=None, microsecond=927000)
    book.save(target / "test-contacts-017.xlsx")
    del book[book.worksheets[0].title]
    book.active["E2"] = demand.isoformat()
    book.save(target / "single-contact.xlsx")
    book.close()

    legacy = target / "legacy"
    shutil.copytree(src / "旧版虚构工作区", legacy)
    import sqlite3
    with sqlite3.connect(legacy / "workbench.sqlite3") as db:
        for key, fn in (
            ("quote_book", lambda book: [r.update(valid_through=validity) for r in book["rows"]]),
            ("contacts", lambda rows: [r.update(demand_at=demand.isoformat(), verified_on=demand.date().isoformat()) for r in rows]),
        ):
            row = db.execute("SELECT value FROM workspace WHERE key=?", (key,)).fetchone()
            value = json.loads(row[0])
            fn(value)
            db.execute("UPDATE workspace SET value=? WHERE key=?", (json.dumps(value), key))

    record = dict(
        quote=str(archive / "业务资料/报价表/Seagate-HDD-Bluelite.xlsx"),
        syntheticQuote=str(target / "test-quote-017.xlsx"),
        contacts=str(target / "test-contacts-017.xlsx"),
        screenshot=str(target / "ui-smoke.png"),
        demand=demand.strftime("%Y-%m-%dT%H:%M:%S"),
        verified=demand.date().isoformat(),
    )
    (target / "ui-input.json").write_text(json.dumps(record, ensure_ascii=False), encoding="utf-8")


if __name__ == "__main__":
    make_fixtures(*(Path(x).resolve() for x in sys.argv[1:]))
