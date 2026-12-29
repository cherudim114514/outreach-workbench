"""Local read-only acceptance. Production files stay outside the distribution."""
import argparse
import json
import re
from collections import Counter
from datetime import datetime, timedelta, timezone
from pathlib import Path

from outreach.legacy import history_snapshot, skip_list
from outreach.planning import approved_quotes, build, company_key, DEFAULT_TEMPLATE, timestamp
from outreach.quotes import import_quotes

AGE = re.compile(r"(\d+)\s+(days?|hrs?|hours?|mins?|minutes?|secs?|seconds?)", re.I)


def load(path):
    return json.loads(path.read_text(encoding="utf-8-sig"))


def person(name):
    return " ".join(sorted(re.findall(r"[^\W_]+", name.casefold())))


def replay(workspace, quote_file, skip_file):
    source = workspace / "outputs/2026-12-09-seagate-hdd-outreach"
    reviews = source / "full-review-v1"
    old = workspace / "mail-workbench-0.3.1"
    now = datetime.fromisoformat("2026-12-09T15:18:00+08:00")
    today = now.date()
    book = import_quotes(quote_file, "Quotation",
                         {"lead": "3–7 business days after payment and order confirmation"})
    approved_catalog = load(reviews / "batch-input.json")["catalog"]
    for row in book["rows"]:
        if not row["blocked"]:
            archived = approved_catalog[row["part"]]["line"].split(" | ")
            assert row["part"] == archived[1] and int(row["price"]) == int(re.sub(r"\D", "", archived[4]))
            row["description"], row["condition"] = archived[2:4]
            row["decision"] = "confirmed"
    cache = load(old / "verified-brokerbin-contacts.json")
    checked = load(source / "contacts-output.json")["results"]
    for row in load(source / "contacts-input.json"):
        cache_key = json.dumps([company_key(row["company"]), person(row["name"])], ensure_ascii=False)
        address = checked[row["id"]].strip().lower()
        if address:
            cache.setdefault(cache_key, {})[address] = dict(verified_on=today.isoformat(), source=row["url"])
    # The completed screening log preserves this decision-time exception, which
    # cannot be reconstructed from a later cache for older contact affiliations.
    unresolved = {(company_key(row["company"]), person(row["name"]), row["part"])
                  for row in load(reviews / "screening.json") if row["reason"] == "联系人归属或历史关系待核实"}
    contacts = []
    for part, report in load(source / "full-demand-output.json").items():
        if report.get("unavailable"):
            continue
        for page in report["pages"]:
            for row in page["rows"]:
                match = AGE.fullmatch(row.get("age", "").strip())
                if not match or row.get("query", "").upper() != part:
                    continue
                name, company = row.get("name", "").strip(), row.get("company", "").strip()
                if person(name) in {"", "a n", "na"}:
                    continue
                observed = timestamp(report["observedAt"])
                unit = match[2].lower()
                seconds = int(match[1]) * (86400 if unit.startswith("day") else 3600 if unit.startswith(("hr", "hour")) else 60 if unit.startswith("min") else 1)
                event = observed - timedelta(seconds=seconds)
                cache_key = json.dumps([company_key(company), person(name)], ensure_ascii=False)
                archived = cache.get(cache_key, {})
                address = row.get("email", "").strip().lower()
                verified = {addr: entry for addr, entry in archived.items()
                            if 0 <= (today - datetime.fromisoformat(entry["verified_on"]).date()).days <= 14}
                if not address and len(verified) == 1:
                    address = next(iter(verified))
                entry = verified.get(address)
                if (company_key(company), person(name), part) in unresolved:
                    entry = None
                contacts.append(dict(company=company, name=name, part=part, email=address,
                                     demand_at=event.isoformat(), verified_on=entry["verified_on"] if entry else today.isoformat(),
                                     verified=bool(entry), source=entry["source"] if entry else page["url"]))
    history = history_snapshot(old / "outreach-history.sqlite3", before=now)
    skip = skip_list(skip_file)
    account = dict(address="sender@example.test", name="Replay", organization="Example",
                   internal_domains=["bluelite.vip", "example.test"])
    snapshot = build(book, contacts, history, set(skip), [], now.astimezone(timezone.utc), today, account, DEFAULT_TEMPLATE,
                     dict(mode="individual", zone="Asia/Shanghai", interval=30))
    actual = {m["to"][0]: set(m["parts"]) for m in snapshot["mails"]}
    expected = {m["to"]: set(m["part"].split("|")) for m in load(reviews / "待发送.json")["rows"] if not m["hold"]}
    counts = Counter(x["reason"] for x in snapshot["held"])
    assert len(approved_quotes(book, today)[0]) == 13
    assert all(len(m["quotes"]) == 13 and [q["part"] for q in m["quotes"][:len(m["parts"])]] == m["parts"]
               for m in snapshot["mails"])
    print(json.dumps(dict(messages=len(actual), merged=sum(len(p) > 1 for p in actual.values()),
                          recipient_part_pairs=sum(map(len, actual.values())), quote_rows=13, excluded_quote_rows=2,
                          same_recipient_parts=actual == expected, input_demand_rows=len(contacts),
                          extra=len(actual.keys()-expected.keys()), missing=len(expected.keys()-actual.keys()),
                          changed=sum(actual[k]!=expected[k] for k in actual.keys() & expected.keys()), holds=counts),
                     ensure_ascii=False, indent=2))
    if actual != expected:
        for m in snapshot["mails"]:
            if set(m["parts"]) != expected.get(m["key"], set()):
                print("Diagnostics", [(t["part"], t["demand_at"], t["verified_on"],
                                        any(h["email"] == t["email"] and h["status"] == "invalid" for h in history))
                                       for t in m["targets"]])
        print("Missing/extra pairs (part numbers only):",
              [sorted(expected[k] - actual.get(k, set())) for k in expected if expected[k] - actual.get(k, set())],
              [sorted(actual[k] - expected.get(k, set())) for k in actual if actual[k] - expected.get(k, set())])
    assert actual == expected


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    for name in ("workspace", "quote_file", "skip_file"):
        parser.add_argument(name, type=Path)
    replay(**vars(parser.parse_args()))

