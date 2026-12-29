import base64
import unittest
from copy import deepcopy
from datetime import datetime, timedelta, timezone
from email.message import EmailMessage
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import MagicMock, patch

from outreach import assist, mail, planning, quotes
from outreach.app import Application, TEST_DIAGNOSTIC, canonical_time, mock_html
from outreach.store import Runner, Store


NOW = datetime(2026, 12, 10, 3, 0, tzinfo=timezone.utc)
TODAY = NOW.date()
ADDRESS = "sender@example.test"
ACCOUNT = dict(address=ADDRESS, name="Sender", organization="Example Hardware", sample_to="self@example.test",
               internal_domains=["example.test"], smtp_host="smtp.example.test", smtp_port=465, smtp_mode="tls",
               imap_host="imap.example.test", imap_port=993, sent_folder="Sent Messages", username=ADDRESS)


def book():
    return {"file":"synthetic.xlsx", "sheet":"Quote", "quoted_on":TODAY.isoformat(), "sha256":"fixture",
            "rows":[dict(part=part, brand="Example", description=part + " SSD", price="100", currency="USD",
                         terms="EXW", lead="3 business days", condition="New", valid_through="2026-12-12",
                         row=n, evidence={}, decision="confirmed", blocked="", issues=[])
                    for n, part in enumerate(["TEST-01", "TEST-02"], 2)]}


def buyer(n=1, part="TEST-01"):
    return dict(company=f"Demo {n} company", name=f"Buyer {n}", email=f"buyer{n}@customer.test", part=part,
                demand_at=(NOW - timedelta(hours=1)).isoformat(), verified_on=TODAY.isoformat(), source="synthetic")


def parameters(mode="individual", **overrides):
    return dict({"mode":mode, "interval":30, "zone":"Asia/Shanghai", "bcc_count":"customers", "bcc_limit":40}, **overrides)


def fake_incoming(mid, sender="buyer1@customer.test", uid="test", kind="reply"):
    m = EmailMessage()
    m["Message-ID"] = f"<{uid}@fixture.test>"
    m["In-Reply-To"] = mid
    m["From"] = sender
    if kind == "bounce":
        m.set_type("multipart/report")
        m.set_param("report-type", "delivery-status")
    if kind == "automatic":
        m["Auto-Submitted"] = "auto-replied"
    return m


class FakeMailbox:
    def __init__(self):
        self.sent = {}
        self.incoming = []
        self.probes = 0
        self.append_count = 0

    def probe(self):
        self.probes += 1

    def inbox(self, cursor, since, *, headers_only=False):
        for uid, message in enumerate(self.incoming, 1):
            if not cursor or uid > cursor[1]:
                yield ("1", uid), message

    def sent_matches(self, mid, expected):
        found = self.sent.get(mid)
        return (int(found is not None), found == expected)

    def append(self, payload):
        self.append_count += 1
        self.sent[mail.parse(payload)["Message-ID"]] = payload


class WorkbenchTests(unittest.TestCase):
    def setUp(self):
        self.temp = TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.store = Store(Path(self.temp.name))
        self.store.put("quote_book", book())
        self.box = FakeMailbox()
        self.delivery = []
        def submit(account, password, recipients, payload, before_data=None):
            if before_data:
                before_data()
            self.delivery.append((recipients,payload))
        self.runner = Runner(self.store, submit=submit)
        self.runner.connection = lambda addr:(ACCOUNT,"test",self.box)

    def plan(self, contacts=None, history=(), skip=(), owners=(), settings=None):
        snapshot = planning.build(self.store.get("quote_book"), contacts or [buyer(), buyer(2)], history, skip, owners,
                                  NOW, TODAY, ACCOUNT, planning.DEFAULT_TEMPLATE, settings or parameters())
        return snapshot | {"account":ACCOUNT, "demo":False}

    def approve(self, snapshot, start=NOW, end=NOW+timedelta(minutes=30)):
        self.store.approve(snapshot, planning.digest(snapshot), start.isoformat(), end.isoformat(), NOW)
        return snapshot["id"]

    def states(self):
        return [m["status"] for m in self.store.orders()["batches"][0]["messages"]]

    def test_screen_and_merge(self):
        prev = dict(parts=["TEST-01"], email=buyer(3)["email"], company_key=planning.company_key(buyer(3)["company"]),
                    purpose="initial", at=(NOW-timedelta(days=10)).isoformat(), status="sent", message_id="<prev@example.test>")
        p = self.plan([buyer(), buyer(), buyer(1,"TEST-02"), buyer(2), buyer(3), buyer(4)],
                      [prev], [buyer(4)["email"]], [{"company":buyer(2)["company"],"owner":"Rep","date":str(TODAY),"active":True}])
        self.assertEqual([(m["key"], m["parts"]) for m in p["mails"]], [(buyer()["email"], ["TEST-01","TEST-02"])])
        self.assertEqual(len(p["held"]), 4)
        conflict = next(row["ownership"][0] for row in p["held"] if row.get("ownership"))
        self.assertEqual(set(conflict), {"company","owner","date","active"})

    def test_follow_up_7_30_rule(self):
        item = buyer() | {"purpose":"follow-up"}
        def record(age, purpose):
            return dict(parts=["TEST-01"],email=item["email"],company_key=planning.company_key(item["company"]),
                        at=(NOW-timedelta(days=age)).isoformat(),purpose=purpose,status="sent",message_id=f"<old{age}@example.test>")
        too_soon = self.plan([item], [record(7, "initial")])
        self.assertIn("不足 7 天", too_soon["held"][0]["reason"])
        good = self.plan([item], [record(8, "initial")])
        self.assertEqual(good["mails"][0]["prior_message_id"], "<old8@example.test>")
        capped = self.plan([item], [record(8, "follow-up"), record(16, "follow-up")])
        self.assertIn("两次跟进", capped["held"][0]["reason"])

    def test_bcc_count_and_sample_override(self):
        p = self.plan([buyer(i) for i in range(41)], settings=parameters("bcc", bcc_limit=25, interval=None))
        self.assertEqual([len(m["bcc"]) for m in p["mails"]], [25,16])
        self.assertEqual(p["settings"]["interval"], 45)
        preview = p["mails"][0]
        preview["cc"] = ["cc@customer.test"]
        preview["prior_message_id"] = "<prior@customer.test>"
        with self.assertRaises(ValueError):
            self.runner.sample(p, 0, ACCOUNT["sample_to"], NOW, "other@customer.test")
        res = self.runner.sample(p, 0, ACCOUNT["sample_to"], NOW, ACCOUNT["sample_to"])
        to, wire = self.delivery[0]
        message = mail.parse(wire)
        self.assertEqual(to, [ACCOUNT["sample_to"]])
        self.assertEqual(str(message["To"]), ACCOUNT["sample_to"])
        for header in ["Cc","Bcc","In-Reply-To","References"]:
            self.assertNotIn(header, message)
        self.assertEqual(str(message["X-Outreach-Sample"]), "yes")
        self.assertTrue(message.get_body(preferencelist=("html",)))
        self.assertTrue(message.get_body(preferencelist=("plain",)))
        self.assertEqual(res["status"], "sent")
        self.assertEqual(self.store.live_history(), [])

    def test_sample_reply_without_thread_headers_links_only_one_matching_sample(self):
        p = self.plan()
        res = self.runner.sample(p, 0, ACCOUNT["sample_to"], NOW, ACCOUNT["sample_to"])
        msg = EmailMessage()
        msg["From"] = ACCOUNT["sample_to"]
        msg["To"] = ACCOUNT["address"]
        msg["Message-ID"] = "<sample-reply@example.test>"
        msg["Date"] = mail.format_datetime(NOW + timedelta(minutes=1))
        msg["Subject"] = "Re: [TEST SAMPLE] " + p["mails"][0]["subject"]
        decoy = deepcopy(msg)
        decoy.replace_header("To", "another@example.test")
        self.box.incoming = [decoy, msg]
        # An earlier version saw this UID before it supported matching the subject alone.
        with patch.object(self.runner, "sample_candidates", return_value=[]):
            self.runner.sync(ADDRESS, self.box, NOW + timedelta(minutes=1))
        self.assertEqual(self.store.get("cursors")[ADDRESS], ["1", 2])
        self.assertEqual(self.store.get("replies"), [])
        self.runner.sync(ADDRESS,self.box,NOW + timedelta(minutes=2),rescan=True)
        self.runner.sync(ADDRESS,self.box,NOW + timedelta(minutes=3),rescan=True)
        self.assertEqual([(r["mid"],r["evidence"]) for r in self.store.get("replies")], [(res["mid"],"sample-subject")])
        self.assertEqual(self.store.get("cursors")[ADDRESS], ["1", 2])

        app = Application(Path(self.temp.name))
        self.store.put("accounts", {ADDRESS: ACCOUNT})
        self.store.put("account_selected", ADDRESS)
        upload = dict(name="sample-reply.eml", file=base64.b64encode(msg.as_bytes()).decode())
        self.store.put("replies", [])
        with patch("outreach.app.now_utc", return_value=NOW + timedelta(minutes=3)):
            for _ in range(2):
                self.assertIn(res["mid"], app.post("sample-eml", upload)["message"])
        self.assertEqual([(r["mid"], r["evidence"]) for r in self.store.get("replies")], [(res["mid"], "sample-eml")])
        self.assertEqual(self.store.live_history(), [])

        self.runner.sample(p, 0, ACCOUNT["sample_to"], NOW + timedelta(seconds=30), ACCOUNT["sample_to"])
        self.store.put("replies",[])
        self.runner.sync(ADDRESS,self.box,NOW + timedelta(minutes=4),rescan=True)
        self.assertEqual(self.store.get("replies"), [])

    def test_duplicate_quotes_are_visible_and_do_not_block_unrelated_quotes(self):
        app = Application(Path(self.temp.name))
        source = book()
        source["rows"].append({**source["rows"][0], "row": 4})
        self.store.put("quote_book", source)
        with patch("outreach.app.now_utc", return_value=NOW):
            state = app.state()
        self.assertEqual({row["row"] for row in state["quote_issues"]}, {2, 4})
        usable, _ = planning.approved_quotes(source, TODAY)
        self.assertEqual(list(usable), ["TEST-02"])
        app.post("quote-row", {"row": 4, "source_version": state["quote_versions"][4], "decision": "skipped"})
        with self.assertRaisesRegex(ValueError, "这行报价已变化"):
            app.post("quote-row", {"row": 4, "source_version": state["quote_versions"][4], "decision": "confirmed"})
        usable, _ = planning.approved_quotes(self.store.get("quote_book"), TODAY)
        self.assertEqual(list(usable), ["TEST-01", "TEST-02"])

    def test_quote_uses_excel_date_cells_and_validates_comma_grouping(self):
        from openpyxl import Workbook
        workbook = Workbook()
        try:
            sheet = workbook.active
            sheet.append(["完整料号", "Price (unit)", "Expiry Date"])
            sheet.append(["TEST-01", "1,234.50", datetime(2026, 12, 12)])
            sheet.append(["TEST-02", "12,50", datetime(2026, 12, 12)])
            parsed = quotes.read_sheet(sheet, "synthetic.xlsx", "fixture", {})
            self.assertEqual([(r["price"], r["valid_through"]) for r in parsed["rows"]],
                             [("1234.50", "2026-12-12"), ("", "2026-12-12")])
        finally:
            workbook.close()

    def test_contact_excel_sheet_selection_and_row_diagnostics(self):
        from io import BytesIO
        from openpyxl import load_workbook

        app = Application(Path(self.temp.name))
        self.store.put("accounts", {ADDRESS: ACCOUNT})
        self.store.put("account_selected", ADDRESS)
        original = buyer()
        self.store.put("contacts", [original])
        with patch("outreach.app.now_utc", return_value=NOW):
            app.post("preview", {"template": ""})
        workbook = load_workbook(BytesIO(quotes.contact_template()))
        chosen = workbook.active
        chosen.append(["Test Company", "Test Buyer", "buyer1@customer.test", "DEMO-NVME-01",
                       "M393A2K40CB2-CTD", datetime(2026, 12, 10), "虚构资料"])
        chosen.append(["After Repair", "Test Buyer", "buyer2@customer.test", "TEST-01",
                       datetime(2026, 12, 10, 10), datetime(2026, 12, 10), "虚构资料"])
        chosen.append(["Date Only", "Test Buyer", "buyer3@customer.test", "TEST-01",
                       TODAY, TODAY, "虚构资料"])
        ignored = workbook.create_sheet("封面", 0)
        workbook.active = ignored
        with BytesIO() as data:
            workbook.save(data)
            upload = dict(name="contacts.xlsx", file=base64.b64encode(data.getvalue()).decode())
        workbook.close()
        selection = app.post("contact-sheets", upload)
        self.assertEqual(selection["sheets"], ["封面", "联系人"])
        self.assertEqual(selection["active"], "封面")
        upload["ticket"] = selection["ticket"]
        with self.assertRaisesRegex(ValueError, "第一行缺少表头"):
            app.post("contacts", {**upload, "sheet": "封面"})
        self.assertEqual(self.store.get("contacts"), [original])
        self.assertIsNotNone(self.store.get("draft"))
        self.assertEqual(app.post("contacts", {**upload, "sheet": "联系人", "zone": "Asia/Shanghai"}), {"count": 3})
        self.assertIsNone(self.store.get("draft"))
        self.assertEqual(app.state()["contact_file"], {"name": "contacts.xlsx", "sheet": "联系人"})
        with patch("outreach.app.now_utc", return_value=NOW):
            result = app.post("preview", {"template": ""})["snapshot"]
            self.assertEqual([mail["to"] for mail in result["mails"]], [["buyer2@customer.test"]])
            self.assertEqual([(row["source_sheet"], row["source_row"]) for row in result["held"]], [("联系人", 2), ("联系人", 4)])
            self.assertTrue(all("需求时间（demand_at）" in row["reason"] for row in result["held"]))
            demo = app.post("preview", {"demo": True})["snapshot"]
            self.assertEqual(demo["mails"][0]["parts"], ["DEMO-NVME-01"])

    def test_contact_csv_malformed_line_preserves_saved_contacts(self):
        app = Application(Path(self.temp.name))
        self.store.put("contacts", [buyer()])
        csv = "company,name,email,part,demand_at,verified_on,source,purpose\nCompany,Buyer,buyer@customer.test,TEST-01\n"
        with self.assertRaisesRegex(ValueError, r"第 2 行的列数"):
            app.post("contacts", dict(name="bad.csv", file=base64.b64encode(csv.encode()).decode()))
        self.assertEqual(self.store.get("contacts"), [buyer()])

    def test_pending_imports_survive_reopen_and_guard_formal_actions(self):
        from io import BytesIO
        from openpyxl import Workbook

        app = Application(self.store.folder)
        app.runner = self.runner
        self.store.put("accounts", {ADDRESS: ACCOUNT})
        self.store.put("account_selected", ADDRESS)
        self.store.put("contacts", [buyer()])
        workbook = Workbook()
        workbook.active.title = "Offer A"
        workbook.create_sheet("Offer B")
        for sheet, amount in zip(workbook.worksheets, (100, 280)):
            sheet.append(["Part Number", "Price (unit)", "Brand", "Description", "Condition", "Currency", "Terms", "Lead Time", "Expiry Date"])
            sheet.append(["TEST-01", amount, "Example", "Server SSD", "New", "USD", "EXW", "3 business days", "2026-12-12"])
        with BytesIO() as buffer:
            workbook.save(buffer)
            upload = dict(name="offers.xlsx", file=base64.b64encode(buffer.getvalue()).decode())
        workbook.close()

        def formal_actions_are_blocked(instance, draft, label):
            commands = {"preview": {}, "approve": {"seal": draft["seal"]},
                        "sample": {"seal": draft["seal"], "index": 0, "to": ACCOUNT["sample_to"],
                                   "confirmed": ACCOUNT["sample_to"]}}
            for command, args in commands.items():
                with self.subTest(command=command, label=label), self.assertRaisesRegex(ValueError, label + "有待处理"):
                    instance.post(command, args)

        with patch("outreach.app.now_utc", return_value=NOW), patch("outreach.store.now_utc", return_value=NOW):
            app.post("quotes", {**upload, "sheet": "Offer A"})
            original = app.post("preview", {})
            self.assertIn("USD 100 per unit", original["snapshot"]["mails"][0]["text"])
            stale = app.post("begin-import", {"kind": "quotes", "name": upload["name"]})
            latest = app.post("begin-import", {"kind": "quotes", "name": upload["name"]})
            reopened = Application(self.store.folder)
            self.assertEqual(reopened.state()["pending_imports"]["quotes"], latest)
            formal_actions_are_blocked(reopened, original, "报价")
            with self.assertRaisesRegex(ValueError, "其他窗口"):
                app.post("quotes", {**upload, "sheet": "Offer B", "ticket": stale["ticket"]})
            with self.assertRaisesRegex(ValueError, "其他窗口"):
                app.post("cancel-import", {"kind": "quotes", "ticket": stale["ticket"]})
            app.post("quotes", {**upload, "sheet": "Offer B", "ticket": latest["ticket"]})
            self.assertIsNone(reopened.state()["draft"])
            updated = app.post("preview", {})
            message = updated["snapshot"]["mails"][0]
            self.assertEqual(updated["snapshot"]["book"]["sheet"], "Offer B")
            self.assertEqual(message["quotes"][0]["evidence"]["price"]["raw"], "280")
            self.assertIn("USD 280 per unit", message["text"])
            self.assertIn("USD 280 per unit", message["html"])
            self.assertNotIn("USD 100", message["text"] + message["html"])
            sample = {"index": 0, "to": ACCOUNT["sample_to"], "confirmed": ACCOUNT["sample_to"]}
            app.post("sample", {**sample, "seal": updated["seal"]})
            to, payload = self.delivery[-1]
            self.assertEqual(to, [ACCOUNT["sample_to"]])
            parsed = mail.parse(payload)
            self.assertEqual(str(parsed["To"]), ACCOUNT["sample_to"])
            self.assertNotIn("Cc", parsed)
            self.assertNotIn("Bcc", parsed)
            for subtype in ("html", "plain"):
                self.assertIn("USD 280 per unit", parsed.get_body(preferencelist=(subtype,)).get_content())

            broken = dict(name="broken.xlsx", file=base64.b64encode(b"broken zip").decode())
            with self.assertRaisesRegex(ValueError, "无法读取 Excel"):
                app.post("contact-sheets", broken)
            formal_actions_are_blocked(reopened, updated, "联系人")
            self.assertEqual(reopened.state()["contact_count"], 1)
            self.assertIsNone(reopened.state()["contact_file"])
            demo = app.post("preview", {"demo": True})
            app.post("sample", {**sample, "seal": demo["seal"]})
            self.assertEqual(self.delivery[-1][0], [ACCOUNT["sample_to"]])
            self.assertIn("DEMO-NVME-01", mail.parse(self.delivery[-1][1])["Subject"])
            ticket = reopened.state()["pending_imports"]["contacts"]["ticket"]
            reopened.post("cancel-import", {"kind": "contacts", "ticket": ticket})
            self.assertEqual(reopened.state()["pending_imports"], {})
            self.assertEqual(reopened.post("preview", {})["snapshot"]["mails"][0]["to"], [buyer()["email"]])

    def test_configured_interval_controls_preview_window_queue_and_submission(self):
        app = Application(self.store.folder)
        app.runner = self.runner
        self.store.put("accounts", {ADDRESS: ACCOUNT})
        self.store.put("account_selected", ADDRESS)
        self.store.put("contacts", [buyer()])
        self.store.put("preferences", parameters(interval=30))
        self.assertIsNone(app.preferences()["interval"])
        approval = {"confirmation": "确认发送", "starts": "2026-12-10T11:01", "ends": "2026-12-10T11:02"}
        now = NOW.replace(second=47)
        with patch("outreach.app.now_utc", return_value=now), patch.object(app.store, "secret", return_value="synthetic"):
            single = app.post("preview", {"overrides": {"interval": "12"}})
            self.assertEqual(single["snapshot"]["settings"]["interval"], 12)
            app.post("preferences", {"interval": "12"})
            self.assertEqual(app.preferences()["interval"], 12)
            self.store.put("contacts", [buyer(1), buyer(2), buyer(3)])
            preview = app.post("preview", {})
            self.assertEqual(preview["snapshot"]["settings"]["interval"], 12)
            seal = preview["seal"]
            with patch("outreach.store.now_utc", return_value=now + timedelta(minutes=1)):
                with self.assertRaisesRegex(ValueError, "间隔无法"):
                    app.post("approve", {**approval, "seal": seal})
            with patch("outreach.store.now_utc", return_value=now):
                app.post("approve", {**approval, "seal": seal})
            self.assertEqual(app.state()["order"]["batches"][0]["interval"], 12)
            app.post("preferences", {"interval": ""})
            self.assertIsNone(app.preferences()["interval"])

        start = NOW + timedelta(minutes=1)
        for seconds, sent in ((-1, 0), (0, 1), (11, 1), (12, 2), (23, 2), (24, 3)):
            self.runner.tick(start + timedelta(seconds=seconds))
            self.assertEqual(len(self.delivery), sent)
        with self.store.transaction() as db:
            approved = db.execute("SELECT seal, snapshot FROM batch").fetchone()
        self.assertEqual(approved["seal"], seal)
        self.assertEqual([item["attempted"] for item in app.state()["order"]["batches"][0]["messages"]],
                         [(start + timedelta(seconds=i)).isoformat() for i in (0, 12, 24)])

    def test_approval_seal_and_diff(self):
        p = self.plan()
        incoming = deepcopy(p)
        incoming["mails"][0]["quotes"][0]["price"] = "110"
        incoming["mails"][0]["text"] += "\nChanged"
        with self.assertRaisesRegex(ValueError,"版本"):
            self.store.approve(incoming, planning.digest(p), NOW.isoformat(), (NOW+timedelta(hours=1)).isoformat(), NOW)
        change = planning.differences(p,incoming)[0]
        self.assertEqual(change["prices"][0],["TEST-01",("USD","100"),("USD","110")])
        self.assertIn("+Changed",change["body"])

    def test_scheduled_miss_does_not_submit(self):
        self.approve(self.plan(), NOW+timedelta(minutes=5), NOW+timedelta(minutes=8))
        self.runner.tick(NOW)
        self.runner.tick(NOW+timedelta(minutes=9))
        self.assertEqual(self.store.orders()["batches"][0]["status"],"missed")
        self.assertEqual(self.states(),["queued","queued"])
        self.assertEqual(self.delivery, [])

    def test_pause_restart_send_only_remaining(self):
        ident = self.approve(self.plan())
        self.runner.tick(NOW)
        self.store.pause(ident)
        self.runner.tick(NOW+timedelta(seconds=40))
        self.assertEqual(self.states(),["sent","queued"])
        self.store = Store(self.store.folder)
        self.runner.store = self.store
        self.store.resume(ident,NOW+timedelta(seconds=50))
        self.runner.tick(NOW+timedelta(seconds=50))
        self.runner.tick(NOW+timedelta(seconds=55))
        self.assertEqual(self.states(),["sent","sent"])
        self.assertEqual([to for to,_ in self.delivery], [[buyer()["email"]],[buyer(2)["email"]]])
        self.assertEqual(self.box.append_count,2)

    def test_unknown_submission_requires_reconciliation(self):
        ident = self.approve(self.plan())
        def disconnected(*args, **kwargs):
            self.delivery.append(args[-1])
            raise mail.SubmissionUnknown("time out after DATA")
        self.runner.submit = disconnected
        self.runner.tick(NOW)
        self.runner.tick(NOW+timedelta(seconds=40))
        self.assertEqual(self.states(),["unknown","queued"])
        self.runner.reconcile_pending(ADDRESS)
        self.assertEqual(self.states(),["unknown","queued"])
        with self.assertRaises(ValueError):
            self.store.resume(ident,NOW+timedelta(seconds=45))
        raw = self.delivery[0]
        self.box.sent[mail.parse(raw)["Message-ID"]] = raw
        self.runner.reconcile_pending(ADDRESS)
        self.assertEqual(self.states(),["sent","queued"])
        self.assertEqual(len(self.delivery),1)
        self.assertEqual(self.box.append_count,0)

    def test_accepted_smtp_before_process_interrupt(self):
        self.approve(self.plan())
        with patch.object(self.runner,"reconcile",side_effect=RuntimeError("process stopped")):
            self.runner.tick(NOW)
        self.assertEqual(self.states(),["accepted","queued"])
        self.runner.reconcile_pending(ADDRESS)
        self.assertEqual(self.states(),["sent","queued"])
        self.assertEqual(len(self.delivery),1)
        self.assertEqual(self.box.append_count,1)

    def test_smtp_rejects_partial_bcc_without_submitting_data(self):
        smtp = MagicMock()
        smtp.mail.return_value = (250,b"ok")
        smtp.rcpt.side_effect = [(250,b"ok"),(550,b"unknown")]
        with patch.object(mail.smtplib,"SMTP_SSL",return_value=smtp):
            with self.assertRaises(mail.NotSubmitted):
                mail.smtp_submit(ACCOUNT,"test",["valid@example.test","fail@example.test"],b"sample")
        smtp.data.assert_not_called()

    def test_deadline_after_smtp_connect(self):
        end = NOW + timedelta(minutes=1)
        self.approve(self.plan(), end=end)
        self.runner.clock = MagicMock(side_effect=[NOW, NOW, end])
        self.runner.tick()
        self.assertEqual(self.states(),["queued","queued"])
        self.assertEqual(self.store.orders()["batches"][0]["status"], "missed")
        self.assertIsNone(self.store.last_submit(ADDRESS))
        self.assertEqual(self.delivery,[])

    def test_timeout_pauses_batch_and_reports_submission_certainty(self):
        smtp = MagicMock()
        smtp.mail.return_value = (250, b"ok")
        smtp.rcpt.return_value = (250, b"ok")
        smtp.data.side_effect = TimeoutError
        self.runner.submit = mail.smtp_submit
        self.approve(self.plan())
        with patch.object(mail.smtplib, "SMTP_SSL", return_value=smtp):
            self.runner.tick(NOW)
        self.assertEqual(self.states(), ["unknown", "queued"])
        self.assertEqual(self.store.orders()["batches"][0]["status"], "paused")
        self.assertIn("提交结果超时", self.store.orders()["batches"][0]["reason"])
        with patch.object(mail.smtplib, "SMTP_SSL", side_effect=TimeoutError):
            with self.assertRaisesRegex(mail.RetryableNotSubmitted, "提交正文前"):
                mail.smtp_submit(ACCOUNT, "test", [buyer()["email"]], b"sample")

    def test_pre_data_timeout_can_resume_original_batch_after_confirmation(self):
        batch = self.approve(self.plan())
        normal_submit = self.runner.submit
        self.runner.submit = mail.smtp_submit
        with patch.object(mail.smtplib, "SMTP_SSL", side_effect=TimeoutError):
            self.runner.tick(NOW)
        self.assertEqual(self.states(), ["queued", "queued"])
        self.assertEqual(self.store.orders()["batches"][0]["status"], "paused")
        self.assertIsNone(self.store.last_submit(ADDRESS))
        self.runner.submit = normal_submit
        self.runner.tick(NOW + timedelta(minutes=1))
        self.assertEqual(self.delivery, [])
        self.store.resume(batch, NOW + timedelta(minutes=1))
        self.runner.tick(NOW + timedelta(minutes=1))
        self.assertEqual(self.states(), ["sent", "queued"])

    def test_linked_bounce_pauses_batch_and_holds_invalid_address(self):
        self.approve(self.plan())
        self.runner.tick(NOW)
        mid = self.store.orders()["batches"][0]["messages"][0]["mid"]
        raw = (
            "From: mailer-daemon@example.test\r\nMessage-ID: <failed@example.test>\r\n"
            "Content-Type: multipart/report; report-type=delivery-status; boundary=ds\r\n\r\n"
            "--ds\r\nContent-Type: text/plain\r\n\r\nUndelivered\r\n"
            "--ds\r\nContent-Type: message/delivery-status\r\n\r\n"
            f"Original-Message-ID: {mid}\r\n\r\n"
            "Final-Recipient: rfc822; buyer1@customer.test\r\nStatus: 5.1.1\r\n\r\n--ds--\r\n"
        )
        self.box.incoming = [mail.parse(raw.encode())]
        self.runner.tick(NOW+timedelta(seconds=40))
        self.assertEqual(self.states(),["bounced","queued"])
        self.assertEqual(self.store.orders()["batches"][0]["status"],"paused")
        self.assertEqual(self.store.get("history")[0]["status"],"invalid")

    def test_delivery_delay_is_ignored_and_partial_bcc_bounce_tracks_only_failed_recipient(self):
        self.approve(self.plan(settings=parameters("bcc", bcc_limit=2)))
        self.runner.tick(NOW)
        mid = self.store.orders()["batches"][0]["messages"][0]["mid"]
        def report(action, status):
            return mail.parse((
                "From: mailer-daemon@example.test\r\n"
                f"Message-ID: <{action}@example.test>\r\n"
                "Content-Type: multipart/report; report-type=delivery-status; boundary=ds\r\n\r\n"
                "--ds\r\nContent-Type: message/delivery-status\r\n\r\n"
                f"Original-Message-ID: {mid}\r\n\r\n"
                f"Final-Recipient: rfc822; buyer1@customer.test\r\nAction: {action}\r\nStatus: {status}\r\n\r\n--ds--\r\n"
            ).encode())
        self.box.incoming.append(report("delayed", "4.2.0"))
        self.runner.sync(ADDRESS, self.box, NOW + timedelta(minutes=2))
        self.assertEqual(self.states(), ["sent"])
        self.assertEqual(self.store.get("replies"), [])
        self.box.incoming.append(report("failed", "5.1.1"))
        self.runner.sync(ADDRESS, self.box, NOW + timedelta(minutes=3))
        self.assertEqual(self.states(), ["bounced"])
        self.assertEqual([r["email"] for r in self.store.get("replies")], [buyer()["email"]])
        self.assertEqual({r["email"]: r["status"] for r in self.store.live_history() if r["message_id"] == mid},
                         {buyer()["email"]: "bounced", buyer(2)["email"]: "sent"})

    def test_skip_change_and_expiry_prevent_submission(self):
        self.approve(self.plan())
        self.store.put("skip",[buyer(2)["email"]])
        self.runner.tick(NOW)
        self.assertEqual(self.states(),["queued","review"])
        self.assertEqual(self.delivery,[])

    def test_duplicate_quote_created_after_approval_pauses_before_submitting(self):
        self.approve(self.plan())
        revised = self.store.get("quote_book")
        revised["rows"].append({**revised["rows"][0], "row": 4})
        self.store.put("quote_book", revised)
        self.runner.tick(NOW)
        self.assertEqual(self.delivery, [])
        self.assertIn("多行有效报价", self.store.orders()["batches"][0]["reason"])

    def test_scheduled_sample_wakes_in_window_once_and_misses_expired_window(self):
        notice = []
        self.runner.report = notice.append
        snapshot = self.plan(settings=parameters("bcc", bcc_limit=2)) | {"demo": True}
        window = (NOW + timedelta(minutes=1), NOW + timedelta(minutes=3))
        queued = self.runner.sample(snapshot, 0, ACCOUNT["sample_to"], NOW, ACCOUNT["sample_to"], window=window)
        self.runner.tick_sample(NOW)
        self.assertEqual(self.delivery, [])
        self.runner.tick_sample(NOW + timedelta(minutes=2))
        self.runner.tick_sample(window[1])
        self.assertEqual(self.store.orders()["samples"][0]["status"], "sent")
        self.assertEqual(len(self.delivery), 1)
        self.assertEqual(self.delivery[0][0], [ACCOUNT["sample_to"]])
        self.assertEqual(str(mail.parse(self.delivery[0][1])["Message-ID"]), queued["mid"])
        self.assertEqual(self.store.live_history(), [])
        self.assertEqual(self.store.orders()["batches"], [])
        later = NOW + timedelta(minutes=5)
        self.runner.sample(snapshot, 0, ACCOUNT["sample_to"], later, ACCOUNT["sample_to"],
                           window=(later + timedelta(minutes=1), later + timedelta(minutes=2)))
        self.runner.tick_sample(later + timedelta(minutes=3))
        self.assertEqual(self.store.orders()["samples"][0]["status"], "missed")
        self.assertIn("错过定时样信时段", notice[0])
        self.assertEqual(len(self.delivery), 1)

    def test_cancelling_pending_keeps_uncertain_mail_available_for_reconciliation(self):
        batch = self.approve(self.plan())
        self.runner.submit = MagicMock(side_effect=mail.SubmissionUnknown("结果待核"))
        self.runner.tick(NOW)
        before = self.store.orders()["batches"][0]["messages"][0]["mid"]
        self.store.cancel(batch)
        self.assertEqual(self.states(), ["unknown", "cancelled"])
        self.assertEqual(self.store.orders()["batches"][0]["messages"][0]["mid"], before)
        self.assertEqual([row["status"] for row in self.store.live_history()], ["unknown"])

    def test_preflight_owner_change_and_quote_expiry(self):
        self.approve(self.plan())
        self.store.put("owners",[dict(company=buyer()["company"],owner="Another rep",date=str(TODAY),active=True)])
        self.runner.tick(NOW)
        self.assertEqual(self.states(),["review","queued"])

    def test_normal_workbench_entry_points_through_approval_and_submission(self):
        from io import BytesIO
        from openpyxl import Workbook

        app = Application(Path(self.temp.name))
        app.runner = self.runner
        self.store.put("accounts", {ADDRESS: ACCOUNT})
        self.store.put("account_selected", ADDRESS)
        workbook = Workbook()
        sheet = workbook.active
        sheet.title = "Quote"
        sheet.append(["Part Number", "Price (unit)", "Brand", "Description", "Condition", "Currency", "Terms", "Lead Time", "Expiry Date"])
        sheet.append(["TEST-01", 100, "Example", "Server SSD", "New", "USD", "EXW", "3 business days", "2026-12-12"])
        with BytesIO() as data:
            workbook.save(data)
            quote = dict(name="test.xlsx", file=base64.b64encode(data.getvalue()).decode(), sheet="Quote")
        workbook.close()
        target = buyer()
        contact_csv = ",".join(target) + "\n" + ",".join(target.values()) + "\n"
        app.post("quotes", quote)
        app.post("contacts", dict(name="contacts.csv", file=base64.b64encode(contact_csv.encode()).decode()))
        with patch("outreach.app.now_utc", return_value=NOW), patch("outreach.store.now_utc", return_value=NOW), \
                patch.object(app.store, "secret", return_value="synthetic-test-only"):
            app.post("template", {"name": "SSD", **planning.DEFAULT_TEMPLATE, "subject": "Stock: {parts}"})
            preview = app.post("preview", {"template": "SSD"})
            self.assertEqual(preview["snapshot"]["mails"][0]["subject"], "Stock: TEST-01")
            approval = dict(confirmation="确认发送", starts="2026-12-10T11:01", ends="2026-12-10T11:12")
            with self.assertRaisesRegex(ValueError, "预览版本"):
                app.post("approve", {**approval, "seal": "stale"})
            app.post("approve", {**approval, "seal": preview["seal"]})
        self.runner.tick(NOW)
        self.assertEqual(self.delivery, [])
        self.runner.tick(NOW + timedelta(minutes=2))
        self.runner.tick(NOW + timedelta(minutes=3))
        self.assertEqual(len(self.delivery), 1)
        addresses, raw = self.delivery[0]
        self.assertEqual(addresses, [target["email"]])
        self.assertEqual(str(mail.parse(raw)["Subject"]), "Stock: TEST-01")
        self.assertEqual(self.store.orders()["batches"][0]["status"], "complete")

    def test_linked_reply_holds_follow_up(self):
        follow_up = buyer() | {"purpose":"follow-up"}
        prior = dict(parts=["TEST-01"],email=follow_up["email"],company_key=planning.company_key(follow_up["company"]),
                     at=(NOW-timedelta(days=9)).isoformat(),purpose="initial",status="sent",message_id="<old@example.test>")
        self.store.put("history",[prior])
        self.approve(self.plan([follow_up], [prior]))
        self.box.incoming = [fake_incoming(prior["message_id"],uid="auto",kind="automatic"),
                             fake_incoming(prior["message_id"],uid="unknown",sender="unknown@customer.test"),
                             fake_incoming(prior["message_id"],uid="reply")]
        self.runner.tick(NOW)
        self.assertEqual(self.states(),["review"])
        self.assertEqual([row["kind"] for row in self.store.get("replies")],["reply"])
        self.assertEqual(self.delivery,[])

    def test_mock_page_recovery_keeps_progress(self):
        state = dict(part="DEMO-NVME-01", completed=["EARLIER-01"])
        read = lambda path: mock_html(path.rsplit("/",1)[-1], NOW)
        expired = assist.recover_mock(mock_html("expired",NOW),read,state,NOW)
        self.assertEqual(expired["status"],"login")
        self.assertEqual(expired["completed"],["EARLIER-01"])
        changed = assist.recover_mock(mock_html("changed",NOW),read,expired,NOW,lambda entries:"insights")
        self.assertEqual(changed["completed"],["DEMO-NVME-01","EARLIER-01"])
        wrong = mock_html("report",NOW).replace("data-part=\"DEMO-NVME-01\"","data-part=\"BAD-01\"")
        with self.assertRaisesRegex(ValueError,"料号"):
            assist.recover_mock(mock_html("regular",NOW),lambda path:wrong,changed,NOW)
        with self.assertRaisesRegex(ValueError,"窗口"):
            assist.recover_mock(mock_html("regular",NOW),lambda path:mock_html("report",NOW).replace('data-window="14"','data-window="30"'),changed,NOW)

    def test_model_diagnostic_requires_confirmation_and_rejects_extra_fields(self):
        app = Application(Path(self.temp.name))
        request = dict(kind="diagnostic", test=True, fields=TEST_DIAGNOSTIC)
        with patch.object(app.store, "secret", return_value="synthetic-key"), \
                patch.object(assist, "deepseek", return_value={"notes": ["synthetic result"]}) as model:
            with self.assertRaises(ValueError):
                app.post("assist", request)
            with self.assertRaises(ValueError):
                app.post("assist", {**request, "confirmed": True, "fields": {**TEST_DIAGNOSTIC, "recipient": ADDRESS}})
            model.assert_not_called()
            self.assertEqual(app.post("assist", {**request, "confirmed": True})["notes"], ["synthetic result"])
            self.assertEqual(model.call_args.args[-1], TEST_DIAGNOSTIC)

    def test_approval_window_zone(self):
        self.assertEqual(canonical_time("2026-12-10T15:00","Asia/Shanghai"),"2026-12-10T07:00:00+00:00")
        with self.assertRaises(ValueError):
            canonical_time("2026-11-01T01:30","America/New_York")

    def test_windows_secrets_and_offline_send_lock(self):
        offline = Application(Path(self.temp.name) / "offline", verification_only=True)
        for command in ("approve", "sample", "schedule-sample", "reconcile", "resume", "assist"):
            with self.assertRaises(ValueError):
                offline.post(command,{})
        try:
            self.assertEqual(self.store.secret("fake", "synth-key"),"synth-key")
        except OSError as exc:
            if getattr(exc, "winerror", None) != 2:
                raise
            self.skipTest("DPAPI current-user profile is unavailable in this Windows session")
        self.assertNotIn(b"synth-key", self.store.path.read_bytes())


if __name__ == "__main__":
    unittest.main()

