import imaplib
import smtplib
import ssl
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import MagicMock, patch

from outreach import mail_check, planning
from outreach.app import Application
from outreach.store import mail_secret_key


class MailCheckTests(unittest.TestCase):
    def test_saved_secret_is_bound_to_service_and_target(self):
        with TemporaryDirectory() as temp, patch("outreach.mail.protect", side_effect=lambda data, decrypt=False: data):
            app = Application(Path(temp), trial=True)
            fields = dict(provider="qq", address="fixture@qq.com", name="Fixture", organization="Local",
                          sent_folder="Sent Items", password="Synthetic-Only")
            app.post("account", fields.copy())
            account = app.identity()
            self.assertEqual(app.store.secret(mail_secret_key(account)), "Synthetic-Only")
            app.store.secret("mail:fixture@qq.com", "Legacy-Never-Use")
            changed = dict(fields, provider="aliyun", password="")
            with patch("outreach.mail_check.check") as probe:
                with self.assertRaisesRegex(ValueError, "授权码"):
                    app.post("probe", changed.copy())
                probe.assert_not_called()
                with self.assertRaisesRegex(ValueError, "当前邮箱和连接目标"):
                    app.post("account", changed.copy())
                app.post("probe", dict(fields, password=""))
                self.assertEqual(probe.call_args.args[1], "Synthetic-Only")
            app.post("account", dict(changed, password="New-Target-Only"))
            self.assertEqual(app.store.secret(mail_secret_key(account)), "")
            self.assertEqual(app.store.secret(mail_secret_key(app.identity())), "New-Target-Only")
            self.assertEqual(app.store.secret("mail:fixture@qq.com"), "Legacy-Never-Use")

    def test_qq_personal_and_enterprise_domain_rules(self):
        with TemporaryDirectory() as temp:
            app = Application(Path(temp))
            base = dict(name="Fixture", organization="Local")
            qq = app.normalize_account(dict(base, provider="qq", address="fixture@qq.com"))
            self.assertEqual(qq["internal_domains"], [])
            configured = app.normalize_account(dict(base, provider="qq", address="fixture@qq.com", internal_domains="qq.com"))
            self.assertEqual(configured["internal_domains"], ["qq.com"])
            ali = app.normalize_account(dict(base, provider="aliyun", address="fixture@example.test"))
            self.assertEqual(ali["internal_domains"], ["example.test"])
            from tests.test_workbench import NOW, buyer
            test_target = {**buyer(), "name": "Fictional Buyer", "company_key": "fictional", "purpose": "initial"}
            self.assertEqual(planning.contact_conflict({**test_target, "email":"someone@qq.com"}, [], set(), [], NOW, qq), "")
            self.assertEqual(planning.contact_conflict({**test_target, "email":"fixture@qq.com"}, [], set(), [], NOW, qq), "本公司邮箱")
            self.assertEqual(planning.contact_conflict({**test_target, "email":"someone@example.test"}, [], set(), [], NOW, ali), "本公司邮箱")

    def test_presets_are_explicit_and_ignore_old_server_fields(self):
        fields = {"provider": "aliyun", "address": "worker@example.test", "smtp_host": "old.example.test"}
        ali = mail_check.connection_fields(fields)
        self.assertEqual((ali["smtp_host"], ali["imap_port"], ali["username"]),
                         ("smtp.qiye.aliyun.com", 993, "worker@example.test"))
        qq = mail_check.connection_fields(dict(fields, provider="qq"))
        self.assertEqual((qq["smtp_host"], qq["imap_host"]), ("smtp.qq.com", "imap.qq.com"))
        with self.assertRaisesRegex(ValueError, "请选择邮箱服务商"):
            mail_check.connection_fields(dict(fields, provider=""))
        with self.assertRaisesRegex(ValueError, "SMTP 必须使用 TLS"):
            mail_check.connection_fields(dict(fields, provider="custom", smtp_mode="plain",
                smtp_port="465", imap_port="993", imap_host="imap.example.test"))

    def test_offline_and_trial_are_separate_and_credentials_are_not_stored(self):
        with TemporaryDirectory() as temp:
            trial = Application(Path(temp) / "trial", trial=True)
            offline = Application(Path(temp) / "offline", trial=True, verification_only=True)
            payload = dict(provider="qq", address="person@qq.com", password="Synthetic-Test-Secret")
            with patch("outreach.mail_check.check", return_value={"test": True}) as probe:
                with self.assertRaisesRegex(ValueError, "已关闭外部连接"):
                    offline.post("probe", payload.copy())
                probe.assert_not_called()
                given = payload.copy()
                self.assertEqual(trial.post("probe", given), {"test": True})
                self.assertNotIn("password", given)
                probe.assert_called_once()
            self.assertFalse(trial.state()["offline"])
            self.assertTrue(offline.state()["offline"])
            self.assertEqual(trial.store.get("accounts"), {})
            with trial.store.transaction() as db:
                for table in ("secret", "batch", "delivery", "sample_schedule"):
                    self.assertEqual(db.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0], 0)
            self.assertNotIn(payload["password"].encode(), trial.store.path.read_bytes())

    def test_smtp_failure_is_independent_and_only_read_only_imap_commands_are_used(self):
        account = mail_check.connection_fields({"provider": "aliyun", "address": "person@example.test"})
        conn = MagicMock()
        conn.select.return_value = "OK", [b"8"]
        conn.list.return_value = "OK", [b'(\\Sent) "/" "Sent items"']
        with patch("outreach.mail_check.mail.smtp_session",
                   side_effect=smtplib.SMTPAuthenticationError(535, b"secret echo")), \
                patch("outreach.mail_check.CheckIMAP", return_value=conn):
            result = mail_check.check(account, "secret echo")
        self.assertEqual({key: result[key]["status"] for key in ("smtp", "imap", "inbox", "sent")},
                         {"smtp": "failed", "imap": "ok", "inbox": "ok", "sent": "ok"})
        self.assertNotIn("secret echo", str(result))
        self.assertEqual([call.args[0] for call in conn.select.call_args_list], ['"INBOX"', '"Sent items"'])
        self.assertTrue(all(call.kwargs == {"readonly": True} for call in conn.select.call_args_list))
        self.assertEqual([call[0] for call in conn.mock_calls], ["login", "select", "list", "select", "shutdown"])

    def test_imap_rejection_does_not_claim_folder_results(self):
        account = mail_check.connection_fields({"provider": "qq", "address": "person@qq.com"})
        conn = MagicMock()
        conn.login.side_effect = imaplib.IMAP4.error("echo from server")
        with patch("outreach.mail_check.mail.smtp_session"), patch("outreach.mail_check.CheckIMAP", return_value=conn):
            result = mail_check.check(account, "unused-test-value")
        self.assertEqual([result[k]["status"] for k in ("smtp", "imap", "inbox", "sent")],
                         ["ok", "failed", "skipped", "skipped"])
        self.assertNotIn("echo from server", str(result))
        self.assertEqual([call[0] for call in conn.mock_calls], ["login", "shutdown"])

    def test_fixed_tls_and_timeout_diagnostics(self):
        self.assertIn("证书校验未通过", mail_check.issue(ssl.SSLCertVerificationError("sensitive"), "IMAP"))
        self.assertIn("超时", mail_check.issue(TimeoutError("sensitive"), "SMTP"))
        self.assertNotIn("sensitive", mail_check.issue(TimeoutError("sensitive"), "SMTP"))
