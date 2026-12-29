import hashlib
import html
import json
import re
import unicodedata
from collections import defaultdict
from datetime import date, datetime, timedelta, timezone
from decimal import Decimal
from difflib import unified_diff
from string import Formatter
from uuid import uuid4

from .quotes import part_key, row_problems, string

DEFAULT_TEMPLATE = {
    "subject": "Supply Offer: {parts}",
    "intro": "I’m {sender} with {organization}. We supply server and IT hardware. Please see our indicative pricing below.",
    "closing": "Pricing and availability are subject to confirmation.\n\nPlease let me know the part number, quantity and condition you need.\n\nBest regards,\n{sender}\n{channels}",
}
FIELDS = {"parts", "sender", "organization", "channels", "name", "company"}
SAFE_EMAIL = re.compile(r"[A-Z0-9.!#$%&'*+/=?^_{|}~\x60-]+@[A-Z0-9](?:[A-Z0-9.-]*[A-Z0-9])?\.[A-Z]{2,63}", re.I | re.ASCII)


def timestamp(value):
    dt = datetime.fromisoformat(value)
    if dt.tzinfo is None:
        raise ValueError("需求时间必须包含时区")
    return dt.astimezone(timezone.utc)


def email(value):
    candidate = string(value).lower()
    if len(candidate) > 254 or not SAFE_EMAIL.fullmatch(candidate):
        raise ValueError("请填写一个完整邮箱地址")
    mailbox, domain = candidate.split("@")
    if len(mailbox) > 64 or mailbox.startswith(".") or mailbox.endswith(".") or ".." in candidate or any(
        label.startswith("-") or label.endswith("-") or len(label) > 63 for label in domain.split(".")
    ):
        raise ValueError("邮箱地址格式无效")
    return candidate


def company_key(value):
    words = " ".join(re.findall(r"[^\W_]+", unicodedata.normalize("NFKC", string(value)).casefold()))
    return re.sub(r"(?:\s+(?:ltd|limited|inc|llc|corp|corporation|gmbh|bv|co))+$", "", words).replace(" ", "")


def person_key(value):
    return " ".join(sorted(re.findall(r"[^\W_]+", unicodedata.normalize("NFKC", string(value)).casefold())))


def owner_conflicts(target, owners):
    return [{k: owner[k] for k in ("company", "owner", "date", "active")}
            for owner in owners
            if owner.get("email", "").lower() == target["email"]
            or company_key(owner["company"]) == target["company_key"]]


def digest(data):
    return hashlib.sha256(json.dumps(data, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode()).hexdigest()


def approved_quotes(book, today):
    candidates = defaultdict(list)
    issues = []
    for row in book["rows"]:
        reason = row["blocked"] or ("已选择跳过" if row["decision"] == "skipped" else "")
        problems = [reason] if reason else row_problems(row, today, book["quoted_on"])
        if problems:
            issues.append({"part": row["part"], "row": row["row"], "reason": "；".join(problems), "evidence": row["evidence"]})
        else:
            candidates[row["part"]].append(row)
    usable = {}
    for part, rows in candidates.items():
        if len(rows) == 1:
            usable[part] = rows[0]
            continue
        issues.extend({"part": part, "row": row["row"], "evidence": row["evidence"],
                       "reason": "同一完整料号有多行有效报价，请保留一行并排除其余行"} for row in rows)
    return usable, issues


def contact_conflict(target, history, skip, owners, now, identity, replies=()):
    address, company, part = (target[key] for key in ("email", "company_key", "part"))
    if address in skip:
        return "命中跳过名单"
    if address == email(identity["address"]) or address.split("@")[1] in identity.get("internal_domains", []):
        return "本公司邮箱"
    if any(reply["email"] == address or reply.get("company_key") == company for reply in replies):
        return "有已关联回信，请先查看往来"
    if any(owner["active"] for owner in owner_conflicts(target, owners)):
        return "客户正在跟进，请先核对负责人"
    matching = [row for row in history if part in row["parts"] and
                (row["email"] == address or row["company_key"] == company)]
    if any(row["email"] == address and row["status"] == "invalid" for row in history):
        return "收件地址已确认无效"
    if any(row["status"] in {"pending", "unknown"} for row in matching):
        return "已有同料号发信结果待核"
    sent = [row for row in matching if row["status"] in {"sent", "bounced"}]
    if target["purpose"] == "initial":
        return "公司或联系人已收过该料号" if sent else ""
    previous = sorted((row for row in sent if row["email"] == address and row["status"] == "sent"),
                      key=lambda row: row["at"], reverse=True)
    if not previous:
        return "无同邮箱同料号的已核实原信"
    latest = timestamp(previous[0]["at"])
    if timestamp(target["demand_at"]) < latest + timedelta(days=7):
        return "新需求距上次已核实发送不足 7 天"
    if sum(row["purpose"] == "follow-up" and timestamp(row["at"]) >= now - timedelta(days=30) for row in sent if row["email"] == address) >= 2:
        return "同邮箱同料号近 30 天已有两次跟进"
    if not previous[0].get("message_id"):
        return "原信缺少可引用的 Message-ID"
    target["prior_message_id"] = previous[0]["message_id"]
    return ""


def screen(contacts, quote_map, history, skip, owners, now, today, identity, replies=()):
    normalized, held = [], []
    def hold(row, reason):
        held.append({**row, "reason": reason})
    for raw in contacts:
        row = {**raw, "part": part_key(raw.get("part")), "company_key": company_key(raw.get("company")),
               "purpose": raw.get("purpose") or "initial"}
        try:
            event, verified = contact_dates(row)
            if not timedelta() <= now - event <= timedelta(days=14):
                raise ValueError("需求时间（demand_at）超出近 14 天，或晚于当前时间")
            if row["part"] not in quote_map:
                raise ValueError("完整料号（part）未匹配到本批有效报价，请核对料号及报价的审核状态")
            if not row["company_key"] or person_key(row.get("name")) in {"", "a n", "na"} or not row.get("source"):
                raise ValueError("缺少发布人、公司或核实依据")
            if row["purpose"] not in {"initial", "follow-up"}:
                raise ValueError("联系类型不明")
            try:
                row["email"] = email(row.get("email"))
            except ValueError as exc:
                raise ValueError("邮箱（email）无效，请填写一个完整的邮箱地址") from exc
            if not 0 <= (today - verified).days <= 14 or row.get("verified") is False:
                raise ValueError("核实日期（verified_on）须为近 14 天内的实际核实日期")
            row["demand_at"] = event.isoformat()
        except (ValueError, KeyError, TypeError) as exc:
            hold(row, str(exc))
            continue
        normalized.append(row)
    identities = defaultdict(set)
    for row in normalized:
        identities[row["email"]].add((row["company_key"], person_key(row["name"])))
    same_person, same_company = set(), set()
    chosen = defaultdict(list)
    for row in sorted(normalized, key=lambda row: row["demand_at"], reverse=True):
        person = row["company_key"], person_key(row["name"]), row["part"]
        company = row["company_key"], row["part"]
        if person in same_person:
            hold(row, "同一买家同料号仅保留最新记录")
            continue
        same_person.add(person)
        reason = ""
        if len(identities[row["email"]]) != 1:
            reason = "同一个邮箱关联多个联系人或公司"
        if not reason:
            reason = contact_conflict(row, history, skip, owners, now, identity, replies)
        if not reason and company in same_company:
            reason = "同公司同料号已有候选"
        if reason:
            row["ownership"] = owner_conflicts(row, owners)
            hold(row, reason)
            continue
        same_company.add(company)
        row["ownership"] = owner_conflicts(row, owners)
        chosen[row["email"]].append(row)
    grouped = []
    for address, rows in chosen.items():
        purposes = {(row["purpose"], row.get("prior_message_id", "")) for row in rows}
        if len(purposes) > 1:
            for row in rows:
                hold(row, "同一收件人同时命中首次与跟进，或多个原邮件，请拆批确认")
            continue
        grouped.append(rows)
    return grouped, held


def contact_dates(row):
    if row.get("demand_problem"):
        raise ValueError(row["demand_problem"])
    value = string(row.get("demand_at"))
    example = "2026-12-11T14:30:00+08:00"
    try:
        event = datetime.fromisoformat(value)
    except ValueError as exc:
        raise ValueError(f"需求时间（demand_at）格式无效，请填写实际需求时间，例如 {example}") from exc
    if event.tzinfo is None:
        raise ValueError(f"需求时间（demand_at）须含小时、分钟和时区，例如 {example}；Excel 本地时间可在导入时填写来源时区")
    try:
        verified = date.fromisoformat(string(row.get("verified_on")))
    except ValueError as exc:
        raise ValueError("核实日期（verified_on）格式无效，请填写实际核实日期，格式为 YYYY-MM-DD") from exc
    try:
        return event.astimezone(timezone.utc), verified
    except OverflowError as exc:
        raise ValueError("需求时间（demand_at）超出可用范围，请核对日期和时区") from exc


def format_field(pattern, values):
    for _, field, spec, conversion in Formatter().parse(pattern):
        if field is not None and (field not in FIELDS or spec or conversion):
            raise ValueError(f"模板变量不支持：{field}")
    return pattern.format_map(values).strip()


def render(rows, quotes, account, template, mode="individual"):
    address = email(account["address"])
    recipients = list(dict.fromkeys(row["email"] for row in rows))
    parts = [part for part in quotes if any(row["part"] == part for row in rows)]
    order = list(dict.fromkeys([*parts, *quotes]))
    values = dict(parts=" / ".join(parts), sender=account["name"], organization=account["organization"],
                  name=rows[0]["name"] if mode == "individual" else "",
                  company=rows[0]["company"] if mode == "individual" else "",
                  channels=account.get("channels", ""))
    subject = format_field(template["subject"], values)
    if not subject or any(char in subject for char in "\r\n\x00"):
        raise ValueError("模板必须生成单行邮件主题")
    if mode == "bcc" and any(field in {"name", "company"} for pattern in template.values()
                             for _, field, _, _ in Formatter().parse(pattern)):
        raise ValueError("密送模板需使用通用正文，请移除客户姓名及公司变量")
    greeting = f'Hi {values["name"]},' if values["name"] else "Hello,"
    intro = format_field(template["intro"], values)
    closing = format_field(template["closing"], values)
    table = []
    labels = ("Brand", "Part Number", "Description", "Condition", "Indicative Unit Price", "Terms", "Estimated Lead Time")
    for part in order:
        quote = quotes[part]
        price = f'{quote["currency"]} {Decimal(quote["price"]):,f} per unit'
        table.append([quote["brand"], part, quote.get("description") or "–", quote["condition"], price, quote["terms"], quote["lead"]])
    escape = html.escape
    markup = "<div>" + "".join(f"<p>{escape(p).replace(chr(10), '<br>')}</p>" for p in (greeting, intro))
    markup += '<table style="border-collapse:collapse;font-size:13px" cellpadding="6" border="1"><thead><tr style="background:#153047;color:white">'
    markup += "".join(f"<th>{escape(label)}</th>" for label in labels) + "</tr></thead><tbody>"
    for cells in table:
        markup += "<tr>" + "".join(
            f"<td><strong>{escape(value)}</strong></td>" if i in {1, 4} else f"<td>{escape(value)}</td>"
            for i, value in enumerate(cells)
        ) + "</tr>"
    markup += "</tbody></table>"
    markup += "".join(f"<p>{escape(p).replace(chr(10), '<br>')}</p>" for p in closing.split("\n\n")) + "</div>"
    plain = "\n\n".join([greeting, intro, "\n".join([" | ".join(labels), *[" | ".join(x) for x in table]]), closing])
    return dict(
        key="|".join(recipients), from_address=address, from_name=account["name"],
        to=recipients if mode == "individual" else [address], cc=[], bcc=recipients if mode == "bcc" else [],
        subject=subject, text=plain, html=markup, targets=rows, parts=parts,
        quotes=[quotes[part] for part in order], prior_message_id=rows[0].get("prior_message_id", ""),
    )


def build(book, contacts, history, skip, owners, now, today, account, template, settings, replies=()):
    quotes, issues = approved_quotes(book, today)
    groups, held = screen(contacts, quotes, history, skip, owners, now, today, account, replies)
    if settings["mode"] == "bcc":
        limit = int(settings.get("bcc_limit", 0))
        if limit < 1 or settings.get("bcc_count") not in {"customers", "envelopes"}:
            raise ValueError("密送计数方式与单封人数上限需先确认")
        kept = []
        for group in groups:
            if any(row["purpose"] != "initial" for row in group):
                held.extend({**row, "reason": "跟进需要引用原信，请改用逐封"} for row in group)
            else:
                kept.append(group)
        groups = [sum(kept[i:i + limit], []) for i in range(0, len(kept), limit)]
    mails = [render(rows, quotes, account, template, settings["mode"]) for rows in groups]
    count = sum(len(m["bcc"]) for m in mails) if settings["mode"] == "bcc" and settings["bcc_count"] == "customers" else len(mails)
    default_interval = 30 if count <= 40 else 45 if count <= 80 else 60
    interval = settings.get("interval")
    return dict(id=uuid4().hex, book={k: v for k, v in book.items() if k != "rows"}, mails=mails, issues=issues, held=held,
                settings={**settings, "interval": default_interval if interval is None else int(interval)})


def differences(old, new):
    previous = {m["key"]: m for m in old.get("mails", [])}
    result = []
    for mail in new["mails"]:
        before = previous.pop(mail["key"], None)
        if before is None:
            result.append({"change": "新增", "recipient": mail["key"], "subject": mail["subject"]})
        elif digest(before) != digest(mail):
            old_prices = {p["part"]: (p["currency"], p["price"]) for p in before["quotes"]}
            new_prices = {p["part"]: (p["currency"], p["price"]) for p in mail["quotes"]}
            result.append({"change": "修改", "recipient": mail["key"], "subject": mail["subject"],
                           "prices": [[p, old_prices.get(p), new_prices.get(p)] for p in sorted(old_prices.keys() | new_prices.keys())
                                      if old_prices.get(p) != new_prices.get(p)],
                           "body": list(unified_diff((before["subject"] + "\n" + before["text"]).splitlines(),
                                                     (mail["subject"] + "\n" + mail["text"]).splitlines(), lineterm="", n=1))})
    result.extend({"change": "移除", "recipient": m["key"], "subject": m["subject"]} for m in previous.values())
    return result

