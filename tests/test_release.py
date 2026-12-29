import base64
import unittest
from datetime import timedelta
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import Mock, patch

from outreach import planning
from outreach.app import Application
from outreach.store import UpgradePending
from tests.test_workbench import ACCOUNT, NOW, book, buyer


class ReleaseTests(unittest.TestCase):
    def setUp(self):
        scratch = TemporaryDirectory()
        self.addCleanup(scratch.cleanup)
        self.root = Path(scratch.name)

    def test_example_switch_preserves_own_data_and_controls(self):
        trial = Application(self.root / "trial", trial=True, verification_only=True)
        formal = Application(self.root / "formal", verification_only=True)
        formal.store.put("quote_book", book())
        trial.store.put("skip", ["hold@customer.test"])
        trial.store.put("owners", [{"company": "Other", "owner": "Demo", "date": "2026-12-10", "active": True}])
        trial.post("trial-example", {})
        state = trial.state()
        self.assertTrue(state["example_active"])
        self.assertTrue(state["offline"])
        preview = trial.post("preview", {})["snapshot"]
        self.assertTrue(preview["preview_only"])
        self.assertEqual([len(preview["mails"]), len(preview["held"])], [2, 1])
        for command, fields, message in [
            ("begin-import", {"kind": "quotes", "name": "own.xlsx"}, "退出示例"),
            ("contacts", {}, "退出示例"),
            ("probe", {}, "关闭外部连接"),
            ("assist", {}, "关闭外部连接"),
            ("approve", {}, "禁止批准发送"),
            ("resume", {}, "禁止续发"),
        ]:
            with self.subTest(command=command), self.assertRaisesRegex(ValueError, message):
                trial.post(command, fields)
        args = dict(confirmed=True, contacts=state["contact_revision"], quotes=state["book_revision"])
        trial.post("trial-exit-example", args)
        self.assertFalse(trial.state()["example_active"])
        self.assertEqual(trial.store.get("skip"), ["hold@customer.test"])
        self.assertEqual(len(trial.store.get("owners")), 1)
        self.assertEqual(formal.store.get("quote_book"), book())
        csv = b"company,name,email,part,demand_at,verified_on,source\nOwn,Buyer,buyer@own.test,TEST-01,wrong,time,local\n"
        trial.post("contacts", dict(name="own.csv", file=base64.b64encode(csv).decode()))
        with self.assertRaisesRegex(ValueError, "已有本批数据"):
            trial.post("trial-example", {})
        with self.assertRaisesRegex(ValueError, "示例已变化"):
            trial.post("trial-exit-example", args)
        self.assertEqual(trial.store.get("contacts")[0]["company"], "Own")

    def test_contact_and_template_changes_and_expiry_invalidate_preview(self):
        app = Application(self.root / "desk")
        offer = book()
        offer["rows"][0]["valid_through"] = "2026-12-10"
        app.store.put("quote_book", offer)
        app.store.put("contacts", [buyer()])
        app.store.put("accounts", {ACCOUNT["address"]: ACCOUNT})
        app.store.put("account_selected", ACCOUNT["address"])
        with patch("outreach.app.now_utc", return_value=NOW):
            draft = app.post("preview", {})
            self.assertFalse(app.state()["preview_stale"])
            app.store.put("contacts", [buyer(2)])
            self.assertTrue(app.state()["preview_stale"])
            with self.assertRaisesRegex(ValueError, "本批内容已变化"):
                app.post("sample", dict(seal=draft["seal"]))
            app.store.put("contacts", [buyer()])
        with patch("outreach.app.now_utc", return_value=NOW + timedelta(days=1)):
            self.assertTrue(app.state()["preview_stale"])
            with self.assertRaisesRegex(ValueError, "已变化"):
                app.post("approve", dict(confirmation="确认发送", seal=draft["seal"]))
            preview = app.post("preview", {})["snapshot"]
            self.assertFalse(preview["mails"])
            self.assertIn("报价已过期", preview["issues"][0]["reason"])

        with patch("outreach.app.now_utc", return_value=NOW):
            template = dict(planning.DEFAULT_TEMPLATE, name="Saved")
            app.post("template", template)
            old = app.post("preview", {"template": "Saved"})
            app.post("template", dict(template, subject="Updated {parts}"))
            self.assertIsNone(app.state()["draft"])
            with self.assertRaisesRegex(ValueError, "版本已变化"):
                app.post("sample", {"seal": old["seal"]})
            self.assertEqual(app.post("preview", {"template": "Saved"})["snapshot"]["mails"][0]["subject"], "Updated TEST-01")

    def test_close_during_presubmit_leaves_the_formal_message_queued(self):
        from tests.test_workbench import FakeMailbox

        with patch("outreach.app.now_utc", return_value=NOW):
            app = Application(self.root / "stopping", trial=True)
            store = app.store
            store.put("quote_book", book())
            store.put("contacts", [buyer()])
            store.put("accounts", {ACCOUNT["address"]: ACCOUNT})
            store.put("account_selected", ACCOUNT["address"])
            draft = app.post("preview", {})
            store.approve(draft["snapshot"], draft["seal"], NOW.isoformat(),
                          (NOW + timedelta(minutes=5)).isoformat(), NOW)
            app.runner.connection = lambda address: (ACCOUNT, "mock", FakeMailbox())
            submitted = []

            def during_submit(account, password, recipients, payload, *, before_data):
                app.stop.set()
                before_data()
                submitted.append(recipients)

            app.runner.submit = during_submit
            app.runner.tick(NOW)
            self.assertEqual(submitted, [])
            self.assertEqual(store.orders()["batches"][0]["status"], "paused")
            self.assertEqual(store.orders()["batches"][0]["messages"][0]["status"], "queued")

    def test_upgrade_blocks_legacy_queue_without_changing_data(self):
        app = Application(self.root / "installed")
        store = app.store
        with store.transaction() as db:
            db.execute("INSERT INTO batch VALUES ('legacy',?,'legacy','sender','active','','start','end')",
                       ('{"settings":{"interval":30}}',))
            for mid, status, batch in [("queued", "queued", "legacy"), ("sent", "sent", "legacy"),
                                       ("unknown", "unknown", "legacy"), ("sample", "queued", None)]:
                db.execute("INSERT INTO delivery (mid,batch_id,seq,account,mail,status) VALUES (?,?,0,'sender',?,?)",
                           (mid, batch, '{"key":"buyer@customer.test","targets":[]}', status))
            db.execute("INSERT INTO sample_schedule VALUES ('sample','start','end','legacy')")
        store.put("quote_book", book())
        store.put("contacts", [buyer()])
        with patch("outreach.app.now_utc", return_value=NOW):
            draft = app.post("preview", {})
            del draft["snapshot"]["approval_release"]
            draft["seal"] = planning.digest(draft["snapshot"])
            store.put("draft", draft)
            store.put("formal_draft", draft)
        before = store.path.read_bytes()
        with self.assertRaisesRegex(UpgradePending, r"1 个未处理完的批次、1 封待发"):
            store.start_release()
        self.assertEqual(store.path.read_bytes(), before)
        with store.transaction() as db:
            db.execute("UPDATE batch SET status='cancelled'")
            db.execute("UPDATE delivery SET status='cancelled' WHERE mid IN ('queued','sample')")
        store.start_release()
        self.assertEqual(store.get("draft"), draft)
        self.assertEqual(store.get("formal_draft"), draft)
        opened = app.state()
        self.assertTrue(opened["preview_stale"])
        self.assertEqual({m["status"] for m in opened["order"]["batches"][0]["messages"]},
                         {"cancelled", "sent", "unknown"})
        with store.transaction() as db:
            self.assertEqual(dict(db.execute("SELECT mid,status FROM delivery").fetchall()),
                             dict(queued="cancelled", sent="sent", unknown="unknown", sample="cancelled"))

    def test_worker_stops_on_pending_import_or_modified_contacts_before_network(self):
        for action, reason in [("pending", "导入待处理"), ("contacts", "联系人或模板已修改")]:
            with self.subTest(action=action), patch("outreach.app.now_utc", return_value=NOW):
                app = Application(self.root / action)
                store = app.store
                store.put("quote_book", book())
                store.put("contacts", [buyer()])
                store.put("accounts", {ACCOUNT["address"]: ACCOUNT})
                store.put("account_selected", ACCOUNT["address"])
                draft = app.post("preview", {})
                store.approve(draft["snapshot"], draft["seal"], NOW.isoformat(),
                              (NOW + timedelta(minutes=5)).isoformat(), NOW)
                if action == "pending":
                    app.post("begin-import", {"kind": "contacts", "name": "new.csv"})
                else:
                    store.put("contacts", [buyer(2)])
                app.runner.connection = Mock(side_effect=AssertionError("must stop before connecting"))
                app.runner.report = Mock()
                app.runner.tick(NOW)
                app.runner.connection.assert_not_called()
                batch = store.orders()["batches"][0]
                self.assertEqual(batch["status"], "paused")
                self.assertIn(reason, batch["reason"])
