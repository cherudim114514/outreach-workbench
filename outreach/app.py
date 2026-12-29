import argparse
import base64
import hashlib
import hmac
import io
import json
import logging
import os
import secrets
import ssl
import subprocess
import threading
import time
import webbrowser
from functools import partial
from datetime import date, datetime, timedelta, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import urlsplit
from zipfile import BadZipFile, ZipFile
from zoneinfo import ZoneInfo

from openpyxl import load_workbook
from openpyxl.utils.exceptions import InvalidFileException

from . import __version__
from . import assist, legacy, mail, mail_check, planning, quotes
from .store import Runner, Store, UpgradePending, mail_secret_key, now_utc

WEB = Path(__file__).with_name("web")
PROFILE = Path(os.environ.get("LOCALAPPDATA", Path.home())) / "BlueliteX" / "OutreachDesk"
TRIAL_PROFILE = PROFILE.with_name("OutreachFullTrial-0.1.12")
TRIAL_PACKAGE = (WEB.parent / "_full_trial").is_file()
TRIAL_MARKER = ".full-feature-trial"
PREFERENCES = {"mode": "individual", "interval": None, "zone": "Asia/Shanghai", "bcc_count": "customers", "bcc_limit": 0}
IMPORT_KINDS = {"quotes": "报价", "contacts": "联系人"}
TEST_DIAGNOSTIC = {"version": __version__, "step": "模拟邮箱核对", "error_type": "TimeoutError"}


def validate_mail_password(password):
    if (not isinstance(password, str) or not password or len(password) > 1024 or
            not password.isascii() or any(ord(c) < 32 or ord(c) == 127 for c in password)):
        raise ValueError("请输入服务商支持的邮箱密码或客户端授权码。")


def canonical_time(local, zone):
    value = datetime.fromisoformat(local)
    if value.tzinfo:
        raise ValueError("时段请输入所选时区的本地时间")
    tz = ZoneInfo(zone)
    first, second = value.replace(tzinfo=tz, fold=0), value.replace(tzinfo=tz, fold=1)
    if first.utcoffset() != second.utcoffset():
        raise ValueError("所选时段落在夏令时切换点，请改选")
    return first.astimezone(timezone.utc).isoformat()


def send_settings(base, changes):
    result = {**base}
    for field in ("mode", "zone", "interval", "bcc_limit"):
        if changes.get(field) not in (None, ""):
            result[field] = changes[field]
    try:
        ZoneInfo(result["zone"])
    except (ValueError, KeyError) as exc:
        raise ValueError("时区无法识别。北京时间请填 Asia/Shanghai。") from exc
    interval = int(result["interval"]) if result["interval"] is not None else None
    result.update(interval=interval, bcc_limit=int(result["bcc_limit"]), bcc_count="customers")
    if result["mode"] not in {"individual", "bcc"} or (interval is not None and not 1 <= interval <= 86400):
        raise ValueError("发送方式或发送间隔无效")
    if not 0 <= result["bcc_limit"] <= 10000 or (result["mode"] == "bcc" and not result["bcc_limit"]):
        raise ValueError("请填写有效的单封密送人数上限")
    return result


def file_bytes(data, extensions):
    filename = str(data["name"]).replace("\\", "/").rsplit("/", 1)[-1]
    if Path(filename).suffix.lower() not in extensions:
        raise ValueError("文件类型不符")
    raw = base64.b64decode(data["file"], validate=True)
    if not 0 < len(raw) <= 10 * 1024 * 1024:
        raise ValueError("文件须小于 10 MB")
    return filename, raw


def mock_html(kind, now):
    if kind in {"regular", "changed", "expired"}:
        label = "Search Demand Reports"
        link = {
            "regular": f'<a data-entry="reports" data-label="{label}" href="/mock/report">Demand reports →</a>',
            "changed": f'<a data-entry="insights" data-label="{label}" href="/mock/changed-report">Insights / Demand →</a>',
            "expired": "<p>会话已过期。点击工作台的模拟登录继续。</p>",
        }[kind]
        session = "expired" if kind == "expired" else "ready"
        content = f'<main data-session="{session}"><h2>模拟交易平台</h2>{link}</main>'
    else:
        part = "DEMO-NVME-01"
        demand = (now - timedelta(hours=1)).isoformat()
        content = (
            f'<main data-report="demand" data-window="14"><h2>近 14 天需求</h2><table cellpadding="8" border="1">'
            f'<tr><th>Part</th><th>Company</th><th>Contact</th></tr><tr data-part="{part}" data-name="Demo Buyer" '
            f'data-company="Demo Hardware" data-email="buyer@example.test" data-demand-at="{demand}" '
            f'data-verified-on="{now.date()}"><td>{part}</td><td>Demo Hardware</td><td>Demo Buyer</td></tr></table></main>'
        )
    return ('<!doctype html><html lang="zh"><meta charset="utf-8"><title>模拟交易平台</title>'
            '<style>body{font-family:Segoe UI,sans-serif;margin:24px;color:#173329;background:#f4f9f6}a{color:#07694e}</style>'
            + content + '</html>')


class Application:
    def __init__(self, folder, verification_only=False, *, trial=False, mail_test_ca=None):
        self.folder = folder
        self.store = Store(folder)
        self.trial = trial or TRIAL_PACKAGE
        self.verification_only = verification_only
        self.mail_context = ssl.create_default_context(cafile=mail_test_ca) if mail_test_ca else mail.TLS
        self.mock_mail_only = bool(mail_test_ca)
        self.stop = threading.Event()
        self.runner = Runner(self.store, report=self.notice, mailbox_factory=self.mailbox,
                             submit=partial(mail.smtp_submit, context=self.mail_context),
                             stopping=self.stop.is_set if self.trial else None)
        self.mail_check_lock = threading.Lock()
        self.token = secrets.token_urlsafe(32)

    def notice(self, message):
        self.store.put("notice", message)
        if os.name == "nt" and not self.verification_only:
            # Shell notification remains non-modal. Failure still leaves the notice in the app.
            script = ("Add-Type -AssemblyName System.Windows.Forms; Add-Type -AssemblyName System.Drawing; "
                      "$n = New-Object System.Windows.Forms.NotifyIcon; "
                      "$n.Icon = [System.Drawing.SystemIcons]::Warning; $n.Visible = $true; "
                      "$n.BalloonTipTitle = 'Outreach Workbench'; "
                      "$n.BalloonTipText = 'Open the workbench to review a paused or missed batch.'; "
                      "$n.ShowBalloonTip(6500); Start-Sleep -Seconds 7; $n.Dispose()")
            try:
                subprocess.Popen(["powershell.exe", "-NoProfile", "-NonInteractive", "-Command", script],
                                 creationflags=subprocess.CREATE_NO_WINDOW)
            except OSError:
                logging.warning("Windows notification unavailable")

    def state(self):
        store = self.store
        with store.transaction() as db:
            db.execute("BEGIN")
            state = {key: store.get(key, db=db) for key in
                     ("quote_book", "account_selected", "accounts", "templates", "draft", "notice", "mock")}
            state.update(version=__version__, order=store.orders(db), contact_count=len(store.get("contacts", [], db)),
                         skip_count=len(store.get("skip", db=db)), owner_count=len(store.get("owners", db=db)),
                         preferences=self.preferences(db), model=store.get("model", "", db),
                         diagnostic=store.get("diagnostic", db=db), test_diagnostic=TEST_DIAGNOSTIC,
                         contact_file=store.get("contact_file", db=db), pending_imports=self.pending_imports(db))
            contacts = store.get("contacts", [], db)
            state["contact_revision"] = planning.digest(contacts)
            state["book_revision"] = planning.digest(state["quote_book"])
            state["offline"] = self.verification_only
            state["trial"] = self.trial
            state["mail_presets"] = mail_check.PRESETS
            state["default_mail_provider"] = "qq" if self.trial else "aliyun"
            state["saved_mail_targets"] = [account["address"] for account in state["accounts"].values()
                if db.execute("SELECT 1 FROM secret WHERE id=?", (mail_secret_key(account),)).fetchone()]
            state["legacy_mail_targets"] = [account["address"] for account in state["accounts"].values()
                if account["address"] not in state["saved_mail_targets"] and
                db.execute("SELECT 1 FROM secret WHERE id=?", ("mail:" + account["address"],)).fetchone()]
            state["show_mock"] = self.verification_only and (
                not self.trial or (os.environ.get("OUTREACH_TEST_WINDOW") == "1" and
                                   os.environ.get("OUTREACH_TEST_MOCK") == "1"))
            state["example_active"] = self.trial and store.get("example_active", False, db)
            state["mail_setup"] = "请先添加发件邮箱"
            if state["account_selected"]:
                account = state["accounts"][state["account_selected"]]
                try:
                    mail.validate_connection(account)
                except (ValueError, TypeError) as exc:
                    state["mail_setup"] = str(exc)
                else:
                    state["mail_setup"] = "" if account["address"] in state["saved_mail_targets"] else "请保存当前连接目标的邮箱授权码"
        prefs = state["preferences"]
        local = now_utc().astimezone(ZoneInfo(prefs["zone"]))
        state["local_time"] = local.strftime("%Y-%m-%dT%H:%M")
        if state["draft"]:
            active_zone = state["draft"]["snapshot"]["settings"]["zone"]
            state["batch_time"] = now_utc().astimezone(ZoneInfo(active_zone)).strftime("%Y-%m-%dT%H:%M")
            if not state["pending_imports"]:
                state["preview_stale"] = not self.preview_is_current(state["draft"]["snapshot"])
        if state["quote_book"]:
            book = state["quote_book"]
            usable, state["quote_issues"] = planning.approved_quotes(book, local.date())
            state["usable_parts"] = list(usable)
            state["quote_versions"] = {row["row"]: planning.digest([book["sha256"], book["sheet"], row]) for row in book["rows"]}
        return state

    def preferences(self, db=None):
        saved = self.store.get("preferences", {}, db)
        # Earlier releases stored 30 for the built-in starting value and had no automatic mode.
        if "interval_automatic" not in saved and saved.get("interval") == 30:
            saved["interval"] = None
        return send_settings(PREFERENCES, saved)

    def pending_imports(self, db=None):
        return self.store.get("pending_imports", {}, db)

    def require_imports_ready(self):
        pending = self.pending_imports()
        if pending:
            labels = "、".join(IMPORT_KINDS[kind] for kind in IMPORT_KINDS if kind in pending)
            raise ValueError(f"{labels}有待处理的导入变动。请完成读取，或明确放弃变动并沿用已导入的数据。")

    def begin_import(self, kind, name):
        entry = {"ticket": secrets.token_urlsafe(24), "name": str(name).replace("\\", "/").rsplit("/", 1)[-1][:255]}
        self.store.put("pending_imports", {**self.pending_imports(), kind: entry})
        return entry

    def check_import(self, kind, ticket):
        pending = self.pending_imports().get(kind)
        if not pending or pending["ticket"] != ticket:
            raise ValueError("导入状态已在其他窗口变化，请刷新并重新选择文件。")
        return pending

    def finish_import(self, kind, db=None):
        pending = self.pending_imports(db)
        pending.pop(kind, None)
        self.store.put("pending_imports", pending, db)

    def identity(self):
        account = self.store.get("accounts").get(self.store.get("account_selected"))
        if not account:
            raise ValueError("请先保存发件身份")
        return account

    def build_preview(self, template_name, demo=False, changes=None):
        store = self.store
        changes = changes or {}
        if not demo:
            self.require_imports_ready()
        pref = send_settings(self.preferences(), changes)
        now = now_utc()
        today = now.astimezone(ZoneInfo(pref["zone"])).date()
        account = store.get("accounts").get(store.get("account_selected"))
        preview_only = not account
        example = not demo and self.trial and store.get("example_active", False)
        if preview_only:
            account = dict(address="preview@example.invalid", name="Demo Sender", organization="Example Hardware",
                           channels="", internal_domains=[], sample_to="")
        if demo:
            today_mark = today.isoformat()
            part = "DEMO-NVME-01"
            book = dict(file="本机生成的演示报价", sha256="demo", sheet="DEMO", quoted_on=today_mark, rows=[
                dict(row=1, part=part, brand="Example Hardware", description="Demo enterprise SSD", currency="USD",
                     price="123.45", quantity="5", condition="New", terms="EXW", lead="3–5 business days",
                     valid_through=today_mark, issues=[], blocked="", evidence={}, decision="confirmed")])
            contacts = [dict(part=part, company="Example Buyer", name="Demo Buyer", email="buyer@example.invalid",
                             demand_at=(now - timedelta(hours=1)).isoformat(), verified_on=today_mark, source="本机虚构数据")]
            history, skip, owners, replies = [], set(), [], []
            pref = {**pref, "mode": "individual"}
        else:
            book = store.get("quote_book")
            if not book:
                raise ValueError("请先导入本批报价表")
            contacts = store.get("contacts", [])
            history, skip, owners = store.live_history(), set(store.get("skip")), store.get("owners")
            replies = [reply for reply in store.get("replies") if reply["kind"] == "reply" and not reply.get("sample")]
        templates = store.get("templates")
        if template_name and template_name not in templates:
            raise ValueError("所选模板已不存在，请重新选择。")
        template = templates.get(template_name, planning.DEFAULT_TEMPLATE)
        identity = {**account, "internal_domains": []} if demo else account
        snapshot = planning.build(book, contacts, history, skip, owners, now, today, identity, template, pref, replies)
        snapshot.update(account=account, template_name=template_name, template=template, demo=demo, overrides=changes,
                        approval_release=__version__)
        if preview_only:
            snapshot["preview_only"] = True
        if example:
            snapshot["example"] = True
        if not demo:
            snapshot["contacts_revision"] = planning.digest(contacts)
        return snapshot

    def preview_is_current(self, snapshot):
        if snapshot.get("approval_release") != __version__:
            return False
        try:
            fresh = self.build_preview(snapshot["template_name"], snapshot["demo"], snapshot.get("overrides"))
        except ValueError:
            return False
        fields = ["account", "template", "preview_only", "example", "settings"]
        if not snapshot["demo"]:
            fields.extend(["mails", "book", "held", "issues", "contacts_revision"])
        else:
            # The demo demand time rolls forward. Its quote date and rendered message must still agree.
            fields.append("book")
        return all(fresh.get(key) == snapshot.get(key) for key in fields)

    def post(self, command, data):
        store = self.store
        if command in {"sample", "schedule-sample"}:
            with store.gate:
                draft = store.get("draft")
                if not draft or not hmac.compare_digest(draft["seal"], data["seal"]):
                    raise ValueError("样信版本已变化，请重新预览")
                snapshot = draft["snapshot"]
                if not snapshot["demo"]:
                    self.require_imports_ready()
                if self.verification_only:
                    raise ValueError("离线验收实例已关闭外发")
                if snapshot.get("example") or (self.trial and store.get("example_active", False)):
                    raise ValueError("请先退出练习示例，再发送样信。")
                if snapshot.get("preview_only"):
                    raise ValueError("当前使用演示身份，请先设置发件邮箱并重新预览。")
                if not self.preview_is_current(snapshot):
                    raise ValueError("本批内容已变化，请重新预览后再发样信。")
                index = int(data["index"])
                if not 0 <= index < len(snapshot["mails"]):
                    raise ValueError("请选择当前预览的一封邮件")
                window = None
                if command == "schedule-sample":
                    zone = snapshot["settings"]["zone"]
                    window = tuple(datetime.fromisoformat(canonical_time(data[key], zone)) for key in ("starts", "ends"))
                return self.runner.sample(snapshot, index, data["to"], approved_address=data["confirmed"], window=window)
        if command in {"reconcile", "probe"}:
            if self.verification_only:
                raise ValueError("离线验收实例已关闭外部连接")
            if command == "probe":
                return self.check_mail(data)
            address = self.identity()["address"]
            try:
                added = self.runner.reconcile_pending(address)
            except (OSError, mail.imaplib.IMAP4.error) as exc:
                store.put("diagnostic", dict(version=__version__, step="邮箱核对", error_type=type(exc).__name__))
                raise ValueError("IMAP 邮箱核对中断，请重试。已有发送记录可在本页查看。") from exc
            return {"message": f"邮箱核对完成，新增 {added} 条关联回信或退信。"}
        if command == "assist":
            if self.verification_only or self.mock_mail_only:
                raise ValueError("离线验收实例已关闭外部连接")
            return self.model_help(data)
        with store.gate:
            return self.edit(command, data)

    def require_test_target(self, account):
        if self.mock_mail_only and any(account[key] != "127.0.0.1" for key in ("smtp_host", "imap_host")):
            raise ValueError("复验只允许连接本机虚构邮箱服务器。")

    def mailbox(self, account, password):
        self.require_test_target(account)
        return mail.Mailbox(account, password, context=self.mail_context)

    def check_mail(self, data):
        account = mail_check.connection_fields(data)
        self.require_test_target(account)
        saved = self.store.get("accounts").get(account["address"])
        password = data.pop("password", None)
        if not password and saved and mail_secret_key(account) == mail_secret_key(saved):
            password = self.store.secret(mail_secret_key(saved))
        validate_mail_password(password)
        if not self.mail_check_lock.acquire(blocking=False):
            raise ValueError("已有一次邮箱检查正在进行，请等结果返回后再试。")
        try:
            return mail_check.check(account, password, context=self.mail_context, timeout=2 if self.mock_mail_only else 10)
        finally:
            self.mail_check_lock.release()

    def normalize_account(self, data):
        address = planning.email(data["address"])
        account = {field: quotes.string(data.get(field)) for field in (
                "name", "organization", "channels", "smtp_host", "smtp_port", "smtp_mode", "imap_host",
                "imap_port", "sent_folder", "username", "sample_to")}
        account["address"] = address
        provider = data.get("provider", "")
        if provider or account["smtp_host"] or account["imap_host"]:
            account.update(mail_check.connection_fields({**data, "provider": provider or "custom"}))
            account["provider"] = provider or "custom"
        if not account["name"] or not account["organization"]:
            raise ValueError("请填写发件姓名和公司")
        account["username"] = account["username"] or address
        if account["sample_to"]:
            account["sample_to"] = planning.email(account["sample_to"])
        domain = address.split("@")[1]
        account["internal_domains"] = sorted(set(
            planning.email("check@" + d.strip()).split("@")[1]
            for d in data.get("internal_domains", "").split(",") if d.strip()))
        if domain not in {"qq.com", "foxmail.com"} and provider != "qq":
            account["internal_domains"] = sorted(set([domain, *account["internal_domains"]]))
        return account

    def edit(self, command, data):
        store = self.store
        example = self.trial and store.get("example_active", False)
        if example and (command in {"sheets", "quotes", "contact-sheets", "contacts"} or
                        (command == "begin-import" and data.get("kind") in IMPORT_KINDS)):
            raise ValueError("请先退出示例，再导入自己的表格。")
        if self.verification_only and ((command == "account" and data.get("password")) or
                                       (command == "model" and data.get("key"))):
            raise ValueError("离线试用无需填写密码或密钥，也不会保存它们。")
        if command in {"trial-example", "trial-exit-example"}:
            if not self.trial:
                raise ValueError("示例仅适用于独立试用区。")
            with store.transaction() as db:
                if command == "trial-exit-example":
                    if (not example or data.get("contacts") != planning.digest(store.get("contacts", [], db)) or
                        data.get("quotes") != planning.digest(store.get("quote_book", db=db)) or
                        data.get("confirmed") is not True):
                        raise ValueError("示例已变化，请刷新后再退出。")
                    for key in ["example_active", "contacts", "contact_file", "quote_book", "draft", "formal_draft"]:
                        db.execute("DELETE FROM workspace WHERE key=?", (key,))
                    return {"message": "已退出示例，可以选择自己的表格。"}
                self.require_imports_ready()
                if store.get("quote_book", db=db) or store.get("contacts", [], db):
                    raise ValueError("已有本批数据，未载入示例。")
                now = now_utc()
                today = now.astimezone(ZoneInfo(self.preferences(db)["zone"])).date()
                rows = [dict(row=i, part="DEMO-SSD-" + size, brand="Example", description=size + " enterprise SSD",
                             currency="USD", price=price, quantity="5", condition="New", terms="EXW", lead="3–5 business days",
                             valid_through=(today + timedelta(days=6)).isoformat(), issues=[], blocked="", decision="",
                             evidence={"price": {"cell": "D" + str(i), "raw": price}})
                        for i, (size, price) in enumerate([("1TB", "95"), ("2TB", "155")], 2)]
                store.put("quote_book", dict(file="示例报价", sheet="SSD", sha256="trial-only", quoted_on=today.isoformat(), rows=rows), db)
                buyers = [("Alex", "1TB"), ("Alex", "2TB"), ("Sam", "1TB"), ("Lee", "4TB")]
                contacts = [dict(part="DEMO-SSD-" + size, name=name, company="Example " + name,
                                 email=name.lower()+"@customer.test", demand_at=(now-timedelta(hours=1)).isoformat(),
                                 verified_on=today.isoformat(), source="虚构数据", source_sheet="示例名单", source_row=i)
                            for i, (name, size) in enumerate(buyers, 2)]
                store.put("contacts", contacts, db)
                store.put("contact_file", {"name":"示例名单"}, db)
                store.put("example_active", True, db)
                self.clear_formal_preview(db)
            return {"message": "已载入示例"}
        if command == "account":
            account = self.normalize_account(data)
            address = account["address"]
            accounts = store.get("accounts")
            if account["smtp_host"] or account["imap_host"] or data.get("password"):
                mail.validate_connection(account, allow_missing_sent=True)
            password = data.pop("password", None)
            if password:
                validate_mail_password(password)
            prior_account = accounts.get(address)
            if not self.verification_only:
                self.require_test_target(account)
                if not password and (not prior_account or mail_secret_key(prior_account) != mail_secret_key(account)
                        or not store.secret(mail_secret_key(account))):
                    raise ValueError("请为当前邮箱和连接目标填写本人授权码，再保存身份。")
            accounts[address] = account
            with store.transaction() as db:
                if prior_account and mail_secret_key(prior_account) != mail_secret_key(account):
                    db.execute("DELETE FROM secret WHERE id=?", (mail_secret_key(prior_account),))
                if password:
                    store.secret(mail_secret_key(account), password, db)
                store.put("accounts", accounts, db)
                store.put("account_selected", address, db)
                store.put("draft", None, db)
            return {"message": "已保存"}
        elif command == "select-account":
            if data["address"] not in store.get("accounts"):
                raise ValueError("发件身份不存在")
            store.put("account_selected", data["address"])
        elif command == "preferences":
            prefs = send_settings(PREFERENCES, data)
            store.put("preferences", {**prefs, "interval_automatic": prefs["interval"] is None})
        elif command == "model":
            if data.get("key"):
                store.secret("deepseek", data["key"])
            store.put("model", data["model"].strip())
        elif command in {"begin-import", "cancel-import"}:
            kind = data.get("kind")
            if kind not in IMPORT_KINDS:
                raise ValueError("未知导入类型")
            if command == "begin-import":
                return self.begin_import(kind, data.get("name", ""))
            self.check_import(kind, data.get("ticket"))
            self.finish_import(kind)
        elif command in {"quotes", "sheets", "contacts", "contact-sheets", "skip", "owners"}:
            return self.import_file(command, data)
        elif command == "contact-list":
            rows = store.get("contacts", [])
            return {"rows": rows, "revision": planning.digest(rows)}
        elif command == "contact-row":
            self.require_imports_ready()
            rows = store.get("contacts", [])
            if planning.digest(rows) != data.get("revision"):
                raise ValueError("联系人已在其他窗口更改，请关闭后重新编辑。")
            index = data.get("index")
            if index is not None and (type(index) is not int or not 0 <= index < len(rows)):
                raise ValueError("请重新选择要修改的联系人。")
            if data.get("remove") is True and index is not None:
                rows.pop(index)
            else:
                entry = {key: quotes.string(data.get(key)) for key in quotes.CONTACT_HEADERS}
                entry["part"] = quotes.part_key(entry["part"])
                entry["email"] = planning.email(entry["email"])
                if not all(entry[key] for key in ("name", "company", "source", "part")):
                    raise ValueError("请填写联系人、公司、核实依据和料号。")
                if entry["purpose"] not in ("initial", "follow-up"):
                    raise ValueError("请选择首次开发或跟进。")
                part_choices, _ = planning.approved_quotes(store.get("quote_book") or {"rows": []},
                    now_utc().astimezone(ZoneInfo(self.preferences()["zone"])).date())
                if entry["part"] not in part_choices:
                    raise ValueError("请从本批有效报价中选择主推料号。")
                if data.get("zone"):
                    try:
                        demand_time = datetime.fromisoformat(entry["demand_at"])
                    except ValueError:
                        raise ValueError("请填写客户实际提出需求的日期和时间。") from None
                    if demand_time.tzinfo is None:
                        try:
                            entry["demand_at"] = canonical_time(entry["demand_at"], data["zone"])
                        except (ValueError, KeyError):
                            raise ValueError("需求时间或所属时区无法确认，请核对实际记录。") from None
                event, verified = planning.contact_dates(entry)
                now = now_utc()
                today = now.astimezone(ZoneInfo(self.preferences()["zone"])).date()
                if not timedelta(0) <= now - event <= timedelta(days=14):
                    raise ValueError("实际需求时间应在过去 14 天内，不能晚于现在。")
                if not 0 <= (today - verified).days <= 14:
                    raise ValueError("请填写近 14 天内实际核实过邮箱的日期。")
                if index is None:
                    rows.append({**entry, "source_sheet": "手动添加", "source_row": 1 + max(
                        (r.get("source_row", 0) for r in rows if r.get("source_sheet") == "手动添加"), default=0)})
                else:
                    old = rows[index]
                    if old.get("verified") is False:
                        raise ValueError("该记录尚未核实，请从核实后的名单重新导入。")
                    rows[index] = {**old, **entry}
                    rows[index].pop("demand_problem", None)
            source = store.get("contact_file") or {"name": "本机名单"}
            with store.transaction() as db:
                store.put("contacts", rows, db)
                store.put("contact_file", {**source, "edited": True}, db)
                self.clear_formal_preview(db)
            return {"count": len(rows)}
        elif command == "fill-missing":
            if "quotes" in self.pending_imports():
                raise ValueError("请先完成报价导入。")
            book = store.get("quote_book")
            if not book or planning.digest(book) != data.get("revision"):
                raise ValueError("报价已变动，请刷新后重新查看。")
            count = 0
            for row in book["rows"]:
                if row["blocked"] or row["decision"] == "skipped":
                    continue
                for key in ("currency", "terms", "lead", "valid_through"):
                    value = quotes.string(data.get(key))
                    if not value or row.get(key) or row["evidence"].get(key, {}).get("raw"):
                        continue
                    if key == "currency" and value.upper() not in quotes.CURRENCIES:
                        raise ValueError("币种请用三位代码，如 USD。")
                    if key == "valid_through":
                        date.fromisoformat(value)
                    row[key] = value.upper() if key == "currency" else value
                    count += 1
            if not count:
                raise ValueError("没有可补充的空白项。已有值或原表格式异常的内容，请逐行核对。")
            with store.transaction() as db:
                store.put("quote_book", book, db)
                self.clear_formal_preview(db)
            return {"count": count}
        elif command == "quote-row":
            if "quotes" in self.pending_imports():
                raise ValueError("请先完成或撤销报价导入。")
            book = store.get("quote_book")
            row_number = int(data["row"])
            row = next((r for r in (book or {}).get("rows", []) if r["row"] == row_number), None)
            if row is None or data.get("source_version") != planning.digest([book["sha256"], book["sheet"], row]):
                raise ValueError("这行报价已变化，请关闭窗口并重新打开当前报价行")
            if row["blocked"]:
                raise ValueError("标红或缺货报价保持排除")
            decision = data["decision"]
            if decision not in {"confirmed", "skipped", ""}:
                raise ValueError("审核状态无效")
            for field in ("part", "brand", "description", "condition", "currency", "price", "quantity", "terms", "lead", "valid_through"):
                if field in data:
                    row[field] = quotes.string(data[field])
            row["part"] = quotes.part_key(row["part"])
            row["price"] = quotes.decimal_price(row["price"])
            row["currency"] = row["currency"].upper()
            row["decision"] = decision
            with store.transaction() as db:
                store.put("quote_book", book, db)
                self.clear_formal_preview(db)
        elif command == "template":
            template = {k: data[k] for k in ("subject", "intro", "closing")}
            if not data["name"].strip() or any(len(text) > 6000 for text in template.values()):
                raise ValueError("请填写模板名称，并缩短模板内容")
            for pattern in template.values():
                planning.format_field(pattern, {field: field for field in planning.FIELDS})
            templates = store.get("templates")
            templates[data["name"].strip()] = template
            store.put("templates", templates)
        elif command == "preview":
            snapshot = self.build_preview(data.get("template", ""), bool(data.get("demo")), data.get("overrides"))
            previous = store.get("formal_draft") if not snapshot["demo"] else None
            changes = planning.differences(previous["snapshot"] if previous else {}, snapshot)
            draft = dict(snapshot=snapshot, seal=planning.digest(snapshot), changes=changes)
            with store.transaction() as db:
                store.put("draft", draft, db)
                if not snapshot["demo"]:
                    store.put("formal_draft", draft, db)
            return draft
        elif command == "approve":
            self.require_imports_ready()
            if self.verification_only:
                raise ValueError("离线验收实例禁止批准发送")
            draft = store.get("draft")
            if not draft or draft["snapshot"]["demo"] or data["confirmation"] != "确认发送":
                raise ValueError("请确认当前正式版本的收件人、报价与正文")
            snapshot = draft["snapshot"]
            if snapshot.get("example") or (self.trial and store.get("example_active", False)):
                raise ValueError("请先退出练习示例，再批准正式发信。")
            if snapshot.get("preview_only"):
                raise ValueError("当前使用演示身份，请先设置发件邮箱并重新预览。")
            if not self.preview_is_current(snapshot):
                raise ValueError("报价、联系人、发件身份或邮件内容已变化，请重新生成预览")
            mail.validate_connection(snapshot["account"])
            if not store.secret(mail_secret_key(snapshot["account"])):
                raise ValueError("请先保存发件邮箱密码或授权码")
            zone = snapshot["settings"]["zone"]
            store.approve(snapshot, data["seal"], canonical_time(data["starts"], zone), canonical_time(data["ends"], zone))
        elif command == "pause":
            store.pause(data["id"])
        elif command == "resume":
            if self.verification_only:
                raise ValueError("离线验收实例禁止续发")
            store.resume(data["id"])
        elif command == "cancel":
            store.cancel(data["id"])
        elif command == "cancel-sample":
            self.runner.cancel_sample(data["mid"])
        elif command == "clear-notice":
            store.put("notice", "")
        elif command == "sample-eml":
            _, contents = file_bytes(data, {".eml"})
            address = self.identity()["address"]
            now = now_utc()
            mid = self.runner.record_sample_reply(address, mail.parse(contents), self.runner.sample_candidates(address, now),
                                                 now, store.get("replies"), imported=True)
            if not mid:
                raise ValueError("这份 EML 没有唯一匹配的近期样信")
            return {"message": "已关联测试回信 " + mid}
        elif command == "mock":
            mode = data["mode"]
            prior = store.get("mock", dict(part="DEMO-NVME-01", completed=[]))
            now = now_utc()
            try:
                choice = None
                if data.get("suggest") and not (self.verification_only or self.mock_mail_only):
                    choice = lambda entries: assist.deepseek(store.secret("deepseek"), store.get("model", ""),
                                                             "browser", dict(entries=entries, desired="Demand reports"))["entry"]
                result = assist.recover_mock(mock_html(mode, now), lambda path: mock_html(path.rsplit("/", 1)[-1], now),
                                             prior, now, choice)
            except ValueError as exc:
                result = {**prior, "status": "review", "message": str(exc)}
            result["mode"] = mode
            store.put("mock", result)
            return result
        else:
            raise ValueError("工作台操作无效")
        if command in {"select-account", "preferences", "template"}:
            store.put("draft", None)
        return {"message": "已保存"}

    def import_file(self, command, data):
        store = self.store
        allowed = {"quotes": {".xlsx", ".xlsm"}, "sheets": {".xlsx", ".xlsm"},
                   "contacts": {".csv", ".xlsx"}, "contact-sheets": {".xlsx"},
                   "skip": {".txt", ".md"}, "owners": {".json"}}
        kind = {"quotes": "quotes", "sheets": "quotes", "contacts": "contacts", "contact-sheets": "contacts"}.get(command)
        ticket = data.get("ticket")
        if kind:
            if not ticket and kind not in self.pending_imports():
                ticket = self.begin_import(kind, data.get("name", ""))["ticket"]
            pending = self.check_import(kind, ticket)
        if command in {"contacts", "contact-sheets"} and Path(str(data["name"])).suffix.lower() not in allowed[command]:
            raise ValueError("联系人名单支持 .xlsx 或 .csv，请在 Excel 或 WPS 中另存为其中一种格式。")
        name, raw = file_bytes(data, allowed[command])
        if kind and name != pending["name"]:
            raise ValueError("所选文件与本次登记的导入文件不一致，请重新选择文件。")
        if Path(name).suffix.lower() in {".xlsx", ".xlsm"}:
            try:
                with ZipFile(io.BytesIO(raw)) as zipped:
                    if sum(item.file_size for item in zipped.infolist()) > 100 * 1024 * 1024:
                        raise ValueError("Excel 文件解压后过大，请仅保留本批使用的数据。")
            except BadZipFile as exc:
                raise ValueError("无法读取 Excel 文件，请打开原文件并另存为 Excel 工作簿。") from exc
            with io.BytesIO(raw) as stream:
                try:
                    book = load_workbook(stream, data_only=True, read_only=command.endswith("sheets"), keep_links=False)
                except (InvalidFileException, KeyError, OSError) as exc:
                    raise ValueError("无法读取 Excel 工作簿，请检查文件并重新保存。") from exc
                try:
                    if command == "contact-sheets":
                        sheets = [sheet.title for sheet in book.worksheets]
                        if not sheets:
                            raise ValueError("联系人文件中没有可用的工作表。")
                        return {"sheets": sheets, "active": getattr(book.active, "title", ""), "ticket": ticket}
                    if command == "sheets":
                        store.put("sheet_selection", book.sheetnames)
                        return {"sheets": [ws.title for ws in book.worksheets],
                                "active": getattr(book.active, "title", ""), "ticket": ticket}
                    selected = data.get("sheet")
                    if selected and selected not in book.sheetnames:
                        raise ValueError("找不到所选工作表，请重新选择文件和工作表。")
                    sheet = book[selected] if selected else book.active
                    if sheet not in book.worksheets:
                        raise ValueError("请选择有单元格数据的工作表。")
                    if command == "contacts":
                        return self.save_contacts(name, quotes.read_contacts_sheet(sheet, data.get("zone", "")), sheet.title)
                    if sheet.max_row * sheet.max_column > 400000:
                        raise ValueError("报价工作表过大，请选当前使用的报价列和行")
                    result = quotes.read_sheet(sheet, name, hashlib.sha256(raw).hexdigest(), data.get("defaults", {}))
                    with store.transaction() as db:
                        store.put("quote_book", result, db)
                        self.finish_import("quotes", db)
                        self.clear_formal_preview(db)
                finally:
                    book.close()
            return
        import tempfile
        with tempfile.TemporaryDirectory(dir=self.folder, prefix="import-") as temp:
            path = Path(temp) / ("input" + Path(name).suffix)
            path.write_bytes(raw)
            if command == "contacts":
                return self.save_contacts(name, quotes.contact_rows(path))
            elif command == "skip":
                store.put("skip", legacy.skip_list(path))
            else:
                rows = json.loads(raw.decode("utf-8-sig"))
                if not isinstance(rows, list) or any(
                    not isinstance(row, dict) or not row.get("company") or not row.get("owner")
                    or not isinstance(row.get("active"), bool) for row in rows
                ):
                    raise ValueError("归属名单需包含 company、owner、date 和 active")
                for row in rows:
                    date.fromisoformat(row["date"])
                    if row.get("email"):
                        row["email"] = planning.email(row["email"])
                store.put("owners", rows)
            with store.transaction() as db:
                self.clear_formal_preview(db)

    def clear_formal_preview(self, db):
        draft = self.store.get("draft", db=db)
        if draft and not draft["snapshot"]["demo"]:
            self.store.put("draft", None, db)

    def save_contacts(self, name, rows, sheet=""):
        if not rows:
            raise ValueError("联系人表只有表头或没有数据，请填写名单后重新导入。")
        with self.store.transaction() as db:
            self.store.put("contacts", rows, db)
            self.store.put("contact_file", {"name": name, "sheet": sheet}, db)
            self.finish_import("contacts", db)
            self.clear_formal_preview(db)
        return {"count": len(rows)}

    def model_help(self, data):
        kind = data["kind"]
        if data.get("confirmed") is not True or kind not in {"quote", "draft", "diagnostic"}:
            raise ValueError("逐次确认自有报价行或通用模板文本后可请求辅助")
        fields = data["fields"]
        if kind == "diagnostic":
            expected = TEST_DIAGNOSTIC if data.get("test") is True else self.store.get("diagnostic")
            if not isinstance(fields, dict) or fields != expected or set(fields) != {"version", "step", "error_type"}:
                raise ValueError("诊断记录已变化，请重新查看并确认")
            return assist.deepseek(self.store.secret("deepseek"), self.store.get("model", ""), kind, fields)
        if kind == "quote":
            keys = {"part", "brand", "description", "condition", "currency", "price", "terms", "lead"}
        else:
            keys = {"intro", "closing"}
        if set(fields) != keys or any(not isinstance(value, str) for value in fields.values()):
            raise ValueError("模型输入含未允许字段")
        result = assist.deepseek(self.store.secret("deepseek"), self.store.get("model", ""), kind, fields)
        if kind == "draft":
            for key in keys:
                planning.format_field(result[key], {field: field for field in planning.FIELDS})
        return result

    def worker(self):
        while not self.stop.is_set():
            if not self.verification_only:
                try:
                    self.runner.tick()
                    if not self.stop.is_set():
                        self.runner.tick_sample()
                except Exception:
                    logging.exception("Background queue tick failed")
            self.stop.wait(1)

    def handler(self):
        app = self
        class Handler(BaseHTTPRequestHandler):
            def log_message(self, message, *args):
                pass

            def send(self, status, content, typ="application/json; charset=utf-8"):
                if not isinstance(content, bytes):
                    content = json.dumps(content, ensure_ascii=False).encode()
                self.send_response(status)
                self.send_header("Content-Type", typ)
                self.send_header("Content-Length", str(len(content)))
                self.send_header("Cache-Control", "no-store")
                self.send_header("Referrer-Policy", "no-referrer")
                self.send_header("X-Content-Type-Options", "nosniff")
                self.send_header("X-Frame-Options", "SAMEORIGIN")
                self.send_header("Content-Security-Policy",
                                 "default-src 'none'; script-src 'self'; style-src 'self' 'unsafe-inline'; "
                                 "connect-src 'self'; frame-src 'self' about:; frame-ancestors 'self'; base-uri 'none'; form-action 'none'")
                self.end_headers()
                self.wfile.write(content)

            def permitted(self):
                host = f"127.0.0.1:{self.server.server_port}"
                return self.headers.get("Host") == host and self.headers.get("Origin", "http://" + host) == "http://" + host

            def token_ok(self):
                supplied = self.headers.get("X-Outreach-Token", "").encode("utf-8")
                return hmac.compare_digest(supplied, app.token.encode())

            def do_GET(self):
                if not self.permitted():
                    self.send(403, {"error": "来源无效"})
                    return
                path = urlsplit(self.path).path
                assets = {"/": ("index.html", "text/html"), "/ui.js": ("ui.js", "application/javascript"),
                          "/account.js": ("account.js", "application/javascript"),
                          "/guide.js": ("guide.js", "application/javascript"),
                          "/style.css": ("style.css", "text/css"), "/contact-example.csv": ("contact-example.csv", "text/csv")}
                if path in assets:
                    name, typ = assets[path]
                    self.send(200, (WEB / name).read_bytes(), typ + "; charset=utf-8")
                elif path == "/contact-template.xlsx":
                    self.send(200, quotes.contact_template(), "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet")
                elif path.startswith("/mock/") and path.rsplit("/", 1)[-1] in {"regular","expired","changed","report","changed-report"}:
                    self.send(200, mock_html(path.rsplit("/", 1)[-1], now_utc()).encode(), "text/html; charset=utf-8")
                elif path in {"/api/state", "/api/sheets"} and self.token_ok():
                    try:
                        self.send(200, app.state() if path.endswith("state") else app.store.get("sheet_selection", []))
                    except (ValueError, KeyError) as exc:
                        self.send(400, {"error": str(exc)})
                else:
                    self.send(404, {"error": "页面不存在或需从工作台启动"})

            def do_POST(self):
                if not self.permitted() or not self.token_ok():
                    self.send(403, {"error": "会话无效"})
                    return
                path = urlsplit(self.path).path
                if path in {"/api/probe", "/api/account"}:
                    self.mail_account(path[5:])
                    return
                try:
                    size = int(self.headers.get("Content-Length", 0))
                    if not path.startswith("/api/") or not 0 < size < 15 * 1024 * 1024:
                        raise ValueError("请求大小无效")
                    self.send(200, app.post(path[5:], json.loads(self.rfile.read(size))) or {"message": "已保存"})
                except (ValueError, KeyError, IndexError, TypeError, StopIteration, OSError) as exc:
                    self.send(400, {"error": str(exc) or type(exc).__name__})
                except Exception as exc:
                    app.store.put("diagnostic", dict(version=__version__, step="操作 " + path[5:] if path[5:] in
                                  {"sample", "reconcile", "approve", "contacts", "quotes", "preview", "mock", "assist"}
                                  else "工作台操作", error_type=type(exc).__name__))
                    logging.warning("Operation failed: %s", type(exc).__name__)
                    self.send(500, {"error": f"操作中断 ({type(exc).__name__})，请查看设置"})

            def mail_account(self, command):
                if self.headers.get("Origin") != f"http://127.0.0.1:{self.server.server_port}":
                    self.send(403, {"error": "请从工作台业务邮箱页面检查连接。"})
                    return
                try:
                    size = int(self.headers.get("Content-Length", 0))
                    if not 0 < size <= 8192:
                        raise ValueError()
                    fields = json.loads(self.rfile.read(size))
                    if not isinstance(fields, dict):
                        raise ValueError()
                except (ValueError, UnicodeError):
                    self.send(400, {"error": "邮箱检查输入无效，请重新填写。"})
                    return
                try:
                    result = app.post(command, fields)
                except (ValueError, TypeError) as exc:
                    self.send(400, {"error": str(exc)})
                except Exception:
                    self.send(500, {"error": "本次邮箱检查中断。请核对设置后重试。"})
                else:
                    self.send(200, result)
        return Handler


def desktop_window(url, folder, trial=False):
    host = WEB.parent.parent / "WorkbenchWindow.exe"
    if host.is_file():
        # The session URL stays in the private workspace, never in launch arguments.
        return subprocess.Popen([str(host), str(folder.resolve()), "trial" if trial else "normal"], cwd=host.parent)
    if trial:
        raise RuntimeError("试用需要内置窗口，请使用完整的试用包。")
    locations = [Path(os.environ.get(k, "")) / "Microsoft/Edge/Application/msedge.exe"
                 for k in ("ProgramFiles(x86)", "ProgramFiles", "LOCALAPPDATA")]
    edge = next((path for path in locations if path.is_file()), None)
    if edge:
        subprocess.Popen([str(edge), "--app=" + url, "--user-data-dir=" + str(folder / "browser"),
                          "--no-first-run", "--disable-features=msEdgeSidebarV2"])
    else:
        webbrowser.open(url)


def lock_instance(folder):
    # File lock protects the scheduler across processes and releases on process exit.
    import msvcrt
    path = folder / "running.lock"
    stream = path.open("a+b")
    stream.seek(0)
    try:
        msvcrt.locking(stream.fileno(), msvcrt.LK_NBLCK, 1)
    except OSError:
        stream.close()
        return None
    return stream


def show_startup_error(message):
    import ctypes
    ctypes.windll.user32.MessageBoxW(None, message, "开发信工作台", 0x30)


def main():
    parser = argparse.ArgumentParser(description="个人开发信工作台")
    parser.add_argument("--data", type=Path)
    parser.add_argument("--verify-only", action="store_true")
    parser.add_argument("--background", action="store_true")
    parser.add_argument("--trial", action="store_true")
    parser.add_argument("--no-open", action="store_true")
    args = parser.parse_args()
    args.trial = args.trial or TRIAL_PACKAGE
    if args.verify_only and not args.data:
        parser.error("离线验收须指定单独的工作区")
    args.data = (args.data or (TRIAL_PROFILE if args.trial else PROFILE)).resolve()
    trial_marker = args.data / TRIAL_MARKER
    protected = PROFILE.resolve()
    if args.trial:
        if args.data == protected or protected in args.data.parents or protected in trial_marker.resolve().parents:
            parser.error("试用区不能使用正式工作区")
        if any((directory / ".offline-trial").exists() for directory in (args.data, *args.data.parents)):
            parser.error("全功能试用不能使用旧试用工作区")
        if any((directory / TRIAL_MARKER).exists() for directory in args.data.parents):
            parser.error("请选择独立的试用工作区")
        if not trial_marker.is_file() and (args.data / "workbench.sqlite3").exists():
            parser.error("请选择空目录作为独立试用区")
    elif any((directory / marker).exists() for directory in (args.data, *args.data.parents)
             for marker in (TRIAL_MARKER, ".offline-trial")) or (
             args.verify_only and (args.data == protected or protected in args.data.parents)):
        parser.error("请选择与当前运行模式匹配的独立工作区")
    args.data.mkdir(parents=True, exist_ok=True)
    instance = lock_instance(args.data)
    session = args.data / "session.url"
    release = args.data / "session.release"
    window_ready = args.data / "window.ready"
    session_mode = f"{__version__}:{int(args.trial)}:{int(args.verify_only)}:"

    def release_stamp(url):
        return hashlib.sha256((session_mode + url).encode()).hexdigest()

    if instance is None:
        if not (args.no_open or args.background):
            for _ in range(20):
                try:
                    url = session.read_text(encoding="utf-8")
                    stamp = release_stamp(url)
                    if release.read_text(encoding="utf-8") == stamp and (
                            not args.trial or window_ready.read_text(encoding="utf-8") == stamp):
                        desktop_window(url, args.data, args.trial)
                        return
                except FileNotFoundError:
                    pass
                time.sleep(0.1)
            if not args.trial:
                show_startup_error("工作区正由旧版或其他实例使用。请先处理旧队列并退出旧版后台，再打开 0.1.12。")
        return
    logging.basicConfig(filename=args.data / "app.log", encoding="utf-8", level=logging.WARNING)
    try:
        for old_file in (session, release, window_ready):
            old_file.unlink(missing_ok=True)
        if args.trial:
            trial_marker.touch(exist_ok=True)
        test_ca = os.environ.get("OUTREACH_MAIL_TEST_CA") if (
            TRIAL_PACKAGE and not args.verify_only and os.environ.get("OUTREACH_TEST_WINDOW") == "1") else None
        app = Application(args.data, verification_only=args.verify_only, trial=args.trial, mail_test_ca=test_ca)
        if not app.verification_only:
            try:
                app.store.start_release()
            except UpgradePending as error:
                if not (args.no_open or args.background):
                    show_startup_error(str(error))
                else:
                    logging.warning("%s", error)
                return 1
            if args.trial:
                app.store.suspend_trial_queue()
        with ThreadingHTTPServer(("127.0.0.1", 0), app.handler()) as server:
            url = f"http://127.0.0.1:{server.server_port}/#{app.token}"
            temp_session = session.with_suffix(".tmp")
            temp_session.write_text(url, encoding="utf-8")
            temp_session.replace(session)
            release.write_text(release_stamp(url), encoding="utf-8")
            worker = None
            if not app.verification_only:
                worker = threading.Thread(target=app.worker, name="outreach-scheduler", daemon=True)
                worker.start()
            if not (args.no_open or args.background):
                window = desktop_window(url, args.data, args.trial)
                if args.trial and window is not None:
                    def close_trial():
                        window.wait()
                        app.stop.set()
                        server.shutdown()
                    threading.Thread(target=close_trial, daemon=True).start()
            server.serve_forever()
            if args.trial and worker:
                app.stop.set()
                with app.store.gate:
                    app.store.suspend_trial_queue()
                worker.join()
    finally:
        for old_file in (session, release, window_ready):
            old_file.unlink(missing_ok=True)
        instance.close()


if __name__ == "__main__":
    raise SystemExit(main())

