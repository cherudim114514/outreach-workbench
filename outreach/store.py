import json
import sqlite3
import threading
from contextlib import closing, contextmanager
from copy import deepcopy
from datetime import datetime, timedelta, timezone
from pathlib import Path
from zoneinfo import ZoneInfo

from . import __version__, mail
from .planning import DEFAULT_TEMPLATE, approved_quotes, contact_conflict, digest, email, timestamp

EMPTY = {"accounts": {}, "templates": {}, "replies": [], "skip": [], "owners": [], "history": [], "cursors": {}}
MAIL_TARGET_FIELDS = ("address", "provider", "username", "smtp_host", "smtp_port", "smtp_mode", "imap_host", "imap_port")


def mail_secret_key(account):
    return "mail-target:" + digest([str(account.get(key, "")) for key in MAIL_TARGET_FIELDS])


def now_utc():
    return datetime.now(timezone.utc)


def as_json(value):
    return json.dumps(value, ensure_ascii=False)


class WindowExpired(mail.NotSubmitted):
    pass


class UpgradePending(ValueError):
    pass


class WorkerStopped(mail.RetryableNotSubmitted):
    pass


class Store:
    def __init__(self, folder):
        self.folder = Path(folder)
        self.folder.mkdir(parents=True, exist_ok=True)
        self.path = self.folder / "workbench.sqlite3"
        self.gate = threading.RLock()
        with self.transaction() as db:
            db.executescript("""
                CREATE TABLE IF NOT EXISTS workspace (key TEXT PRIMARY KEY, value TEXT NOT NULL);
                CREATE TABLE IF NOT EXISTS batch (id TEXT PRIMARY KEY, snapshot TEXT NOT NULL, seal TEXT NOT NULL,
                    account TEXT NOT NULL, status TEXT NOT NULL, reason TEXT NOT NULL DEFAULT '',
                    starts TEXT NOT NULL, ends TEXT NOT NULL);
                CREATE TABLE IF NOT EXISTS delivery (mid TEXT PRIMARY KEY, batch_id TEXT,
                    seq INTEGER NOT NULL, account TEXT NOT NULL, mail TEXT NOT NULL, payload BLOB, recipient TEXT,
                    status TEXT NOT NULL, attempted TEXT, reason TEXT NOT NULL DEFAULT '');
                CREATE TABLE IF NOT EXISTS sample_schedule (mid TEXT PRIMARY KEY, starts TEXT NOT NULL,
                    ends TEXT NOT NULL, identity TEXT NOT NULL);
                CREATE TABLE IF NOT EXISTS secret (id TEXT PRIMARY KEY, encrypted BLOB NOT NULL);
            """)

    @contextmanager
    def transaction(self):
        with closing(sqlite3.connect(self.path, timeout=10)) as db, db:
            db.row_factory = sqlite3.Row
            yield db

    def get(self, key, fallback=None, db=None):
        if db is None:
            with self.transaction() as db:
                return self.get(key, fallback, db)
        row = db.execute("SELECT value FROM workspace WHERE key=?", (key,)).fetchone()
        return json.loads(row[0]) if row else deepcopy(EMPTY.get(key, fallback))

    def put(self, key, value, db=None):
        if db is None:
            with self.transaction() as db:
                self.put(key, value, db)
            return
        db.execute("INSERT OR REPLACE INTO workspace VALUES (?,?)", (key, as_json(value)))

    def secret(self, key, value=None, db=None):
        if db is None:
            with self.transaction() as db:
                return self.secret(key, value, db)
        if value is not None:
            db.execute("INSERT OR REPLACE INTO secret VALUES (?,?)", (key, mail.protect(value.encode())))
            return value
        row = db.execute("SELECT encrypted FROM secret WHERE id=?", (key,)).fetchone()
        return mail.protect(row[0], decrypt=True).decode() if row else ""

    def live_history(self, exclude=None):
        result = list(self.get("history"))
        bounced = {(event["mid"], event["email"]) for event in self.get("replies") if event["kind"] == "bounce"}
        with self.transaction() as db:
            records = db.execute("SELECT * FROM delivery WHERE batch_id IS NOT NULL AND status NOT IN ('cancelled','review')").fetchall()
        for row in records:
            if row["mid"] == exclude:
                continue
            status = {
                "queued": "pending", "submitting": "unknown", "accepted": "unknown", "append_started": "unknown",
                "unknown": "unknown", "sent": "sent", "bounced": "bounced",
            }[row["status"]]
            for target in json.loads(row["mail"])["targets"]:
                target_status = status
                if status == "bounced" and (row["mid"], target["email"]) not in bounced:
                    target_status = "sent"
                result.append(dict(email=target["email"], company_key=target["company_key"], parts=[target["part"]],
                                   purpose=target["purpose"], status=target_status, at=row["attempted"], message_id=row["mid"]))
        return result

    def last_submit(self, address, db=None):
        if db is None:
            with self.transaction() as db:
                return self.last_submit(address, db)
        row = db.execute("SELECT MAX(attempted) FROM delivery WHERE account=? AND attempted IS NOT NULL",
                         (address,)).fetchone()
        return timestamp(row[0]) if row[0] else None

    def start_release(self):
        """Require the operator to handle earlier queues in the release that owns them."""
        with self.gate, self.transaction() as db:
            if self.get("approval_release", db=db) == __version__:
                return
            batches = db.execute("SELECT COUNT(*) FROM batch WHERE status IN ('active','paused','missed')").fetchone()[0]
            samples = db.execute("SELECT COUNT(*) FROM sample_schedule s JOIN delivery d ON d.mid=s.mid "
                                 "WHERE d.batch_id IS NULL AND d.status='queued'").fetchone()[0]
            if batches or samples:
                raise UpgradePending(f"旧版有 {batches} 个未处理完的批次、{samples} 封待发定时样信。"
                                     "请回旧版核对并处理，退出旧版后台后再打开 0.1.12。旧队列、草稿和记录均已保留。")
            self.put("approval_release", __version__, db)

    def suspend_trial_queue(self):
        with self.gate, self.transaction() as db:
            reason = "试用窗口已关闭。核对队列后，可在原批准时段内确认续发。"
            db.execute("UPDATE batch SET status='paused',reason=? WHERE status='active'", (reason,))
            db.execute("UPDATE delivery SET status='review', reason=? WHERE status='queued' AND batch_id IS NULL "
                       "AND mid IN (SELECT mid FROM sample_schedule)", ("试用窗口已关闭，定时样信未发送，请重新确认。",))

    def approve(self, snapshot, expected, starts, ends, now=None):
        now = now or now_utc()
        account = snapshot["account"]
        if snapshot.get("example") or snapshot.get("demo") or snapshot.get("preview_only"):
            raise ValueError("示例或演示身份只用于预览，不能批准正式发信")
        if expected != digest(snapshot) or not snapshot["mails"]:
            raise ValueError("预览版本已变化或没有可发送邮件")
        start, end = timestamp(starts), timestamp(ends)
        if start >= end or now >= end:
            raise ValueError("请选择有效的发送时段")
        zone = ZoneInfo(snapshot["settings"]["zone"])
        first_date, last_date = start.astimezone(zone).date(), (end - timedelta(microseconds=1)).astimezone(zone).date()
        if first_date != last_date:
            raise ValueError("请在同一个本地日期内选择发送时段")
        with self.gate, self.transaction() as db:
            if db.execute("SELECT 1 FROM batch WHERE status IN ('active','paused','missed')").fetchone():
                raise ValueError("请先处理当前的待发批次")
            interval = timedelta(seconds=snapshot["settings"]["interval"])
            last = self.last_submit(account["address"], db)
            earliest = max(now, start, last + interval if last else start)
            if earliest + (len(snapshot["mails"]) - 1) * interval >= end:
                raise ValueError("按本批间隔无法在所选时段发完")
            db.execute("INSERT INTO batch VALUES (?,?,?,?,?, ?,?,?)",
                       (snapshot["id"], as_json(snapshot), expected, account["address"], "active", "", start.isoformat(), end.isoformat()))
            for seq, record in enumerate(snapshot["mails"]):
                mid = mail.new_message_id(account["address"])
                db.execute("INSERT INTO delivery (mid,batch_id,seq,account,mail,status) VALUES (?,?,?,?,?,?)",
                           (mid, snapshot["id"], seq, account["address"], as_json(record), "queued"))

    def orders(self, db=None):
        if db is None:
            with self.transaction() as db:
                return self.orders(db)
        batches = [dict(row) for row in db.execute(
            "SELECT id, account, status, reason, starts, ends, snapshot FROM batch ORDER BY rowid DESC LIMIT 30")]
        for batch in batches:
            batch["interval"] = json.loads(batch.pop("snapshot"))["settings"]["interval"]
            rows = db.execute("SELECT mid,mail,status,reason,attempted FROM delivery WHERE batch_id=? ORDER BY seq", (batch["id"],))
            batch["messages"] = [dict(mid=row["mid"], status=row["status"], reason=row["reason"],
                                      recipient=json.loads(row["mail"])["key"], attempted=row["attempted"]) for row in rows]
        samples = [dict(row) for row in db.execute(
            "SELECT d.mid,d.status,d.reason,d.attempted,d.recipient,s.starts,s.ends FROM delivery d "
            "LEFT JOIN sample_schedule s ON s.mid=d.mid WHERE d.batch_id IS NULL ORDER BY d.rowid DESC LIMIT 20")]
        return {"batches": batches, "samples": samples, "replies": self.get("replies", db=db)[-100:]}

    def mark(self, mid, status, reason="", db=None):
        if db is None:
            with self.transaction() as db:
                self.mark(mid, status, reason, db)
            return
        db.execute("UPDATE delivery SET status=?, reason=? WHERE mid=?", (status, reason, mid))

    def batch_state(self, batch_id, status, reason=""):
        if batch_id:
            with self.transaction() as db:
                db.execute("UPDATE batch SET status=?, reason=? WHERE id=?", (status, reason, batch_id))

    def pause(self, batch_id):
        with self.gate, self.transaction() as db:
            db.execute("UPDATE batch SET status='paused', reason='人工暂停' WHERE id=? AND status='active'", (batch_id,))

    def cancel(self, batch_id):
        with self.gate, self.transaction() as db:
            batch = db.execute("SELECT status FROM batch WHERE id=?", (batch_id,)).fetchone()
            if not batch or batch["status"] not in {"paused", "missed"}:
                raise ValueError("请先暂停批次，再取消剩余未提交的邮件")
            db.execute("UPDATE delivery SET status='cancelled' WHERE batch_id=? AND status IN ('queued','review')", (batch_id,))
            db.execute("UPDATE batch SET status='cancelled' WHERE id=? AND status IN ('paused','active','missed')", (batch_id,))

    def resume(self, batch_id, now=None):
        now = now or now_utc()
        with self.gate, self.transaction() as db:
            row = db.execute("SELECT status,ends FROM batch WHERE id=?", (batch_id,)).fetchone()
            if not row or row["status"] != "paused" or timestamp(row["ends"]) <= now:
                raise ValueError("原时段已结束或批次不可续发，请检查状态")
            blocking = db.execute("SELECT 1 FROM delivery WHERE batch_id=? AND status IN ('submitting','accepted','append_started','unknown','review')", (batch_id,)).fetchone()
            if blocking:
                raise ValueError("有受影响邮件，请先对账，或取消其余未提交邮件后重建清单")
            db.execute("UPDATE batch SET status='active', reason='' WHERE id=?", (batch_id,))


class Runner:
    def __init__(self, store, mailbox_factory=mail.Mailbox, submit=mail.smtp_submit, report=None, clock=now_utc,
                 stopping=None):
        self.store = store
        self.mailbox_factory = mailbox_factory
        self.submit = submit
        self.report = report or (lambda message: None)
        self.clock = clock
        self.stopping = stopping or (lambda: False)

    def connection(self, address):
        account = self.store.get("accounts").get(address)
        if not account:
            raise ValueError("发件身份已变更，请重新核对")
        mail.validate_connection(account)
        password = self.store.secret(mail_secret_key(account))
        if not password:
            raise ValueError("请在本机保存邮箱密码或授权码")
        return account, password, self.mailbox_factory(account, password)

    def sync(self, address, box, now, *, rescan=False):
        store = self.store
        cursors = store.get("cursors")
        replies = store.get("replies")
        history = store.get("history")
        imported = {row.get("message_id"): row for row in history if row.get("message_id")}
        samples = self.sample_candidates(address, now)
        last = cursors.get(address)
        since = now - timedelta(days=30)
        for cursor, message in box.inbox(last, since):
            if samples:
                self.record_sample_reply(address, message, samples, now, replies)
            refs, kind, sender, failed = mail.relation(message)
            if refs:
                with store.transaction() as db:
                    rows = [dict(row) for row in db.execute("SELECT * FROM delivery WHERE account=? AND mid IN (" +
                            ",".join("?" for _ in refs) + ")", (address, *refs))]
                matches = {row["mid"]: row for row in rows}
                # In-Reply-To precedes the References chain. Use the first owned message that matches the sender.
                for mid in refs:
                    record = matches.get(mid)
                    if record and record["batch_id"] is None:
                        targets = [{"email": record["recipient"], "company_key": ""}]
                    elif record:
                        targets = json.loads(record["mail"])["targets"]
                    elif mid in imported:
                        targets = [imported[mid]]
                    else:
                        continue
                    matched = [t for t in targets if (t["email"] in failed if kind == "bounce" else t["email"] == sender)]
                    if not matched:
                        continue
                    with store.transaction() as db:
                        for target in {t["email"]: t for t in matched}.values():
                            event = dict(mid=mid, email=target["email"], company_key=target["company_key"], kind=kind,
                                         sample=bool(record and record["batch_id"] is None),
                                         at=now.isoformat(), incoming=str(message.get("Message-ID") or f"{address}/{cursor[0]}/{cursor[1]}"))
                            if not any(all(old[k] == event[k] for k in ("incoming", "mid", "email", "kind")) for old in replies):
                                replies.append(event)
                            if kind == "bounce" and failed[target["email"]] == "5.1.1" and (not record or record["batch_id"]):
                                entry = dict(email=target["email"], company_key=target["company_key"], parts=[],
                                             status="invalid", purpose="initial", at=now.isoformat(), message_id="")
                                if not any(h["email"] == entry["email"] and h["status"] == "invalid" for h in history):
                                    history.append(entry)
                        if kind == "bounce" and record:
                            store.mark(mid, "bounced", "收到关联退信" if len(matched) == len(targets) else "部分密送收件人退信", db)
                            if record["batch_id"]:
                                db.execute("UPDATE batch SET status='paused',reason='收到关联退信，请查看发送记录' "
                                           "WHERE id=? AND status='active'", (record["batch_id"],))
                        store.put("replies", replies, db)
                        store.put("history", history, db)
                    break
            cursors[address] = cursor
            store.put("cursors", cursors)
        if rescan and samples and last:
            earliest = min(timestamp(sample["attempted"]) for sample in samples)
            # The calendar search ignores timezone. Allow the adjacent IMAP server date.
            for cursor, message in box.inbox(None, earliest - timedelta(days=1), headers_only=True):
                if cursor[0] == last[0] and cursor[1] <= last[1]:
                    self.record_sample_reply(address, message, samples, now, replies)
        return replies

    def reconcile(self, record, box):
        mid, status, payload = (record[key] for key in ("mid", "status", "payload"))
        count, exact = box.sent_matches(mid, payload)
        if count == 1 and exact:
            self.store.mark(mid, "sent")
            return
        if count or status != "accepted":
            self.store.mark(mid, "unknown", "发送或已发送副本待核，需按 Message-ID 核对")
            return
        self.store.mark(mid, "append_started")
        box.append(payload)
        count, exact = box.sent_matches(mid, payload)
        if count == 1 and exact:
            self.store.mark(mid, "sent")
        else:
            self.store.mark(mid, "unknown", "IMAP 已发送副本待核")

    def deliver(self, record, account, password, box, now, sample="", before_data=None):
        mid = record["mid"]
        payload, addresses = mail.message_bytes(json.loads(record["mail"]), mid, sample_to=sample)
        with self.store.transaction() as db:
            db.execute("UPDATE delivery SET status='submitting',attempted=?,payload=? WHERE mid=?",
                       (now.isoformat(), payload, mid))
        try:
            def check_before_data():
                if self.stopping():
                    raise WorkerStopped("试用窗口已关闭，邮件尚未提交")
                if before_data:
                    before_data()
            self.submit(account, password, addresses, payload, before_data=check_before_data)
        except WindowExpired:
            with self.store.transaction() as db:
                db.execute("UPDATE delivery SET status='queued',reason='',attempted=NULL,payload=NULL WHERE mid=?", (mid,))
            raise
        except mail.RetryableNotSubmitted as exc:
            if sample:
                self.store.mark(mid, "review", str(exc))
                return
            with self.store.transaction() as db:
                db.execute("UPDATE delivery SET status='queued',reason=?,attempted=NULL,payload=NULL WHERE mid=?", (str(exc), mid))
            raise
        except mail.NotSubmitted as exc:
            self.store.mark(mid, "review", str(exc))
            return
        except mail.SubmissionUnknown as exc:
            self.store.mark(mid, "unknown", str(exc))
            return
        self.store.mark(mid, "accepted")
        self.reconcile({**record, "status": "accepted", "payload": payload}, box)

    def sample(self, snapshot, index, recipient, now=None, approved_address="", *, window=None):
        if snapshot.get("example") or snapshot.get("preview_only"):
            raise ValueError("练习批次或演示身份不能发送样信")
        now = now or now_utc()
        address = snapshot["account"]["address"]
        recipient = email(recipient)
        with self.store.gate:
            account, password, box = self.connection(address)
            if account != snapshot["account"]:
                raise ValueError("发件身份或测试邮箱设置已变化，请重新生成预览")
            if recipient != email(approved_address) or recipient != email(account.get("sample_to")):
                raise ValueError("样信只发送给本人设置并当次确认的测试邮箱")
            if window and (not snapshot.get("demo") or not now < window[0] < window[1]):
                raise ValueError("请为虚构样信选择未来的有效时段")
            if not window:
                box.probe()
            record = snapshot["mails"][index]
            mid = mail.new_message_id(address)
            if window:
                record = {**record, "subject": record["subject"] + " [" + mid[1:9] + "]"}
            with self.store.transaction() as db:
                if db.execute("SELECT 1 FROM delivery d LEFT JOIN sample_schedule s ON s.mid=d.mid "
                              "WHERE d.batch_id IS NULL AND d.account=? AND (d.status IN "
                              "('submitting','accepted','append_started','unknown') OR (d.status='queued' AND s.mid IS NOT NULL))",
                              (address,)).fetchone():
                    raise ValueError("请先处理正在定时或结果待核的样信")
                db.execute("INSERT INTO delivery (mid,batch_id,seq,account,mail,recipient,status) VALUES (?,NULL,0,?,?,?,'queued')",
                           (mid, address, as_json(record), recipient))
                if window:
                    db.execute("INSERT INTO sample_schedule VALUES (?,?,?,?)",
                               (mid, window[0].isoformat(), window[1].isoformat(), digest(account)))
                    return {"mid": mid, "status": "queued", "reason": "定时样信已排队"}
            self.deliver(dict(mid=mid, mail=as_json(record)), account, password, box, now, sample=recipient)
            with self.store.transaction() as db:
                row = db.execute("SELECT status,reason FROM delivery WHERE mid=?", (mid,)).fetchone()
            return dict(row) | {"mid": mid}

    def cancel_sample(self, mid):
        with self.store.gate, self.store.transaction() as db:
            changed = db.execute("UPDATE delivery SET status='cancelled' WHERE mid=? AND batch_id IS NULL "
                                 "AND status='queued' AND mid IN (SELECT mid FROM sample_schedule)", (mid,)).rowcount
            if not changed:
                raise ValueError("样信已不在定时待发队列，请刷新状态")

    def tick_sample(self, now=None):
        if self.stopping():
            return
        store = self.store
        clock = self.clock if now is None else lambda: now
        with store.gate:
            with store.transaction() as db:
                record = db.execute("SELECT d.*,s.starts,s.ends,s.identity FROM sample_schedule s JOIN delivery d "
                                    "ON s.mid=d.mid WHERE d.status='queued' AND s.starts<=? ORDER BY s.starts LIMIT 1",
                                    (clock().isoformat(),)).fetchone()
                if not record:
                    return
                busy = db.execute("SELECT 1 FROM batch WHERE account=? AND status='active'", (record["account"],)).fetchone()
            address, end = record["account"], timestamp(record["ends"])
            current = clock()
            try:
                if current >= end:
                    raise WindowExpired
                last = store.last_submit(address)
                if busy or (last and current < last + timedelta(seconds=30)):
                    return
                account, password, box = self.connection(address)
                if digest(account) != record["identity"]:
                    raise ValueError("发件身份或测试邮箱设置已变化，请重新确认样信")
                box.probe()
                if clock() >= end:
                    raise WindowExpired
                self.deliver(record, account, password, box, clock(), sample=record["recipient"],
                             before_data=lambda: self.check_submission_time(record["mid"], end, clock()))
                with store.transaction() as db:
                    status = db.execute("SELECT status FROM delivery WHERE mid=?", (record["mid"],)).fetchone()[0]
                if status in {"review", "unknown"}:
                    self.report("定时样信需要核对，请查看发送与回信")
            except WindowExpired:
                message = "错过定时样信时段，样信未提交"
                store.mark(record["mid"], "missed", message)
                self.report(message)
            except Exception as exc:
                with store.transaction() as db:
                    status = db.execute("SELECT status FROM delivery WHERE mid=?", (record["mid"],)).fetchone()[0]
                    if status == "queued":
                        store.mark(record["mid"], "review", str(exc) if isinstance(exc, ValueError) else "样信发送前邮箱核对中断", db)
                self.report("定时样信处理已暂停，请在发送与回信中核对")

    def check_submission_time(self, mid, end, now):
        if now >= end:
            raise WindowExpired
        with self.store.transaction() as db:
            db.execute("UPDATE delivery SET attempted=? WHERE mid=?", (now.isoformat(), mid))

    def reconcile_pending(self, address):
        with self.store.gate:
            _, _, box = self.connection(address)
            with self.store.transaction() as db:
                pending = [dict(row) for row in db.execute(
                    "SELECT * FROM delivery WHERE account=? AND status IN ('submitting','accepted','append_started','unknown')", (address,))]
            for record in pending:
                self.reconcile(record, box)
            previous = len(self.store.get("replies"))
            return len(self.sync(address, box, now_utc(), rescan=True)) - previous

    def sample_candidates(self, address, now):
        since = now - timedelta(days=7)
        with self.store.transaction() as db:
            return [dict(row) for row in db.execute(
                "SELECT mid,recipient,payload,attempted FROM delivery WHERE account=? AND batch_id IS NULL "
                "AND status='sent' AND attempted>=? AND payload IS NOT NULL", (address, since.isoformat()))]

    def record_sample_reply(self, address, msg, samples, now, replies, *, imported=False):
        match = mail.link_sample_reply(msg, samples, address)
        if not match:
            return ""
        incoming = str(msg["Message-ID"])
        if not any(row["incoming"] == incoming for row in replies):
            replies.append(dict(mid=match["mid"], email=match["recipient"], company_key="", kind="reply",
                                at=now.isoformat(), incoming=incoming, sample=True,
                                evidence="sample-eml" if imported else "sample-subject"))
            self.store.put("replies", replies)
        return match["mid"]

    def recheck(self, snapshot, record, now, replies):
        settings, identity = snapshot["settings"], snapshot["account"]
        today = now.astimezone(ZoneInfo(settings["zone"])).date()
        candidate = json.loads(record["mail"])
        skip, owners = set(self.store.get("skip")), self.store.get("owners")
        saved_book = self.store.get("quote_book") or {}
        if any(saved_book.get(key) != snapshot["book"].get(key) for key in ("sha256", "sheet", "quoted_on")):
            return "本机报价表版本已变化"
        eligible, issues = approved_quotes(saved_book, today)
        issue_by_row = {issue["row"]: issue["reason"] for issue in issues}
        for quote in candidate["quotes"]:
            if eligible.get(quote["part"]) != quote:
                problem = issue_by_row.get(quote["row"], "报价行已修改，请生成新版本")
                return quote["part"] + " " + problem
        queued = {d["mid"] for d in self.queued_in_batch(record["batch_id"])}
        history = [row for row in self.store.live_history(exclude=record["mid"]) if row["message_id"] not in queued]
        for target in candidate["targets"]:
            prior = target.get("prior_message_id")
            if not timedelta(0) <= now - timestamp(target["demand_at"]) <= timedelta(days=14):
                return "需求时间已超出近 14 天"
            if not 0 <= (today - datetime.fromisoformat(target["verified_on"]).date()).days <= 14:
                return "联系人核实记录已过期"
            why = contact_conflict(target, history, skip, owners, now, identity,
                                   [r for r in replies if r["kind"] == "reply" and not r.get("sample")])
            if why:
                return why
            if prior != target.get("prior_message_id"):
                return "原邮件已变化，请重新预览跟进"
        return ""

    def queued_in_batch(self, batch_id):
        with self.store.transaction() as db:
            return [dict(r) for r in db.execute("SELECT * FROM delivery WHERE batch_id=? AND status='queued' ORDER BY seq", (batch_id,))]

    def tick(self, now=None):
        if self.stopping():
            return
        fixed_time = now is not None
        now = now or self.clock()
        store = self.store
        with store.gate, store.transaction() as db:
            batch = db.execute("SELECT * FROM batch WHERE status='active' ORDER BY rowid LIMIT 1").fetchone()
        if not batch:
            return
        with store.gate:
            with store.transaction() as db:
                if db.execute("SELECT status FROM batch WHERE id=?", (batch["id"],)).fetchone()[0] != "active":
                    return
                uncertain = db.execute("SELECT 1 FROM delivery WHERE batch_id=? AND status IN "
                                       "('submitting','accepted','append_started','unknown','review')", (batch["id"],)).fetchone()
            queued = self.queued_in_batch(batch["id"])
            if uncertain:
                store.batch_state(batch["id"], "paused", "存在发送结果待核或暂停的邮件")
                return
            if not queued:
                store.batch_state(batch["id"], "complete")
                return
            if now >= timestamp(batch["ends"]):
                message = "错过批准的发送时段，剩余邮件等待重新确认"
                store.batch_state(batch["id"], "missed", message)
                self.report(message)
                return
            if now < timestamp(batch["starts"]):
                return
            try:
                snapshot = json.loads(batch["snapshot"])
                if digest(snapshot) != batch["seal"]:
                    raise ValueError("批次版本与确认记录不符")
                if store.get("pending_imports", {}):
                    reason = "报价或联系人导入待处理，发送已暂停"
                    store.batch_state(batch["id"], "paused", reason)
                    self.report(reason)
                    return
                if ("contacts_revision" in snapshot and snapshot["contacts_revision"] != digest(store.get("contacts", []))
                        or "template_name" in snapshot and snapshot["template"] !=
                        store.get("templates").get(snapshot["template_name"], DEFAULT_TEMPLATE)):
                    reason = "联系人或模板已修改，请取消剩余邮件并重新预览确认"
                    store.mark(queued[0]["mid"], "review", reason)
                    store.batch_state(batch["id"], "paused", reason)
                    self.report(reason)
                    return
                last = store.last_submit(batch["account"])
                if last and now < last + timedelta(seconds=snapshot["settings"]["interval"]):
                    return
                account, password, box = self.connection(batch["account"])
                if account != snapshot["account"]:
                    raise ValueError("发件身份或邮箱设置已变化")
                box.probe()
                replies = self.sync(batch["account"], box, now)
                with store.transaction() as db:
                    if db.execute("SELECT status FROM batch WHERE id=?", (batch["id"],)).fetchone()[0] != "active":
                        return
                effective_now = now if fixed_time else self.clock()
                if effective_now >= timestamp(batch["ends"]):
                    message = "核对完成时已超出发送时段，剩余邮件等待重新确认"
                    store.batch_state(batch["id"], "missed", message)
                    self.report(message)
                    return
                for record in queued:
                    reason = self.recheck(snapshot, record, effective_now, replies)
                    if reason:
                        store.mark(record["mid"], "review", reason)
                        store.batch_state(batch["id"], "paused", reason)
                        self.report(reason)
                        return
                def check_deadline():
                    at = effective_now if fixed_time else self.clock()
                    self.check_submission_time(queued[0]["mid"], timestamp(batch["ends"]), at)
                self.deliver(queued[0], account, password, box, effective_now, before_data=check_deadline)
                with store.transaction() as db:
                    result = db.execute("SELECT status,reason FROM delivery WHERE mid=?", (queued[0]["mid"],)).fetchone()
                if result["status"] in {"review", "unknown"}:
                    store.batch_state(batch["id"], "paused", result["reason"])
                    self.report(result["reason"])
            except WindowExpired:
                message = "SMTP 提交前已超出批准的发送时段，剩余邮件等待重新确认"
                store.batch_state(batch["id"], "missed", message)
                self.report(message)
            except mail.RetryableNotSubmitted as exc:
                store.batch_state(batch["id"], "paused", str(exc) + "，可在原批准时段内确认续发")
                self.report(str(exc))
            except Exception as exc:
                store.put("diagnostic", dict(version=__version__, step="批次发送及对账", error_type=type(exc).__name__))
                store.batch_state(batch["id"], "paused", f"发送前核对或对账中断 ({type(exc).__name__})")
                self.report("发送暂停，请在工作台查看状态")

