import ctypes
import imaplib
import re
import smtplib
import ssl
from contextlib import contextmanager
from ctypes import wintypes
from datetime import datetime, timedelta, timezone
from email import policy
from email.message import EmailMessage
from email.parser import BytesParser
from email.utils import format_datetime, formataddr, getaddresses, parsedate_to_datetime
from uuid import uuid4

from .planning import email

MESSAGE_ID = re.compile(r"<[^<>\s\x00-\x1f]+>")
TLS = ssl.create_default_context()


def protect(value, decrypt=False):
    """Store secrets under the current Windows user with DPAPI."""
    class Blob(ctypes.Structure):
        _fields_ = [("length", wintypes.DWORD), ("data", ctypes.POINTER(ctypes.c_ubyte))]
    if not value:
        return b""
    buffer = ctypes.create_string_buffer(value)
    inp = Blob(len(value), ctypes.cast(buffer, ctypes.POINTER(ctypes.c_ubyte)))
    out = Blob()
    crypt = ctypes.windll.crypt32.CryptUnprotectData if decrypt else ctypes.windll.crypt32.CryptProtectData
    if not crypt(ctypes.byref(inp), None, None, None, None, 1, ctypes.byref(out)):
        exc = ctypes.WinError()
        exc.strerror = "Windows 当前用户无法访问凭据保护，请在本人已登录的桌面中打开工作台"
        raise exc
    try:
        return ctypes.string_at(out.data, out.length)
    finally:
        ctypes.windll.kernel32.LocalFree(ctypes.cast(out.data, ctypes.c_void_p))


def validate_connection(account, *, allow_missing_sent=False):
    email(account["address"])
    for prefix in ("smtp", "imap"):
        host = account.get(prefix + "_host", "")
        if not re.fullmatch(r"[a-zA-Z0-9][a-zA-Z0-9.-]{0,251}", host):
            raise ValueError(f"{prefix.upper()} 服务器地址无效")
        if not 1 <= int(account.get(prefix + "_port", 0)) <= 65535:
            raise ValueError(f"{prefix.upper()} 端口无效")
    if account.get("smtp_mode") not in {"tls", "starttls"}:
        raise ValueError("SMTP 必须使用 TLS")
    folder = account.get("sent_folder", "")
    if (not folder and not allow_missing_sent) or len(folder) > 150 or any(c in folder for c in "\x00\r\n"):
        raise ValueError("请配置 Foxmail 同步的 IMAP 已发送文件夹")
    username = account.get("username", "")
    if not username or any(c in username for c in "\r\n\x00"):
        raise ValueError("请输入邮箱登录名")


def message_bytes(mail, mid, *, sample_to=""):
    msg = EmailMessage(policy=policy.SMTP)
    msg["From"] = formataddr((mail["from_name"], mail["from_address"]))
    msg["Date"] = format_datetime(datetime.now(timezone.utc))
    msg["Message-ID"] = mid
    original = [] if sample_to else mail["to"]
    msg["To"] = ", ".join([email(sample_to)] if sample_to else original)
    if sample_to:
        msg["X-Outreach-Sample"] = "yes"
    elif mail["cc"]:
        msg["Cc"] = ", ".join(mail["cc"])
    msg["Subject"] = ("[TEST SAMPLE] " if sample_to else "") + mail["subject"]
    if not sample_to and mail.get("prior_message_id"):
        mid_refs = MESSAGE_ID.findall(mail["prior_message_id"])
        if len(mid_refs) != 1:
            raise ValueError("原邮件 Message-ID 格式无效")
        msg["In-Reply-To"] = mid_refs[0]
        msg["References"] = mid_refs[0]
    msg.set_content(mail["text"], cte="quoted-printable")
    msg.add_alternative(mail["html"], subtype="html", cte="quoted-printable")
    recipients = [email(sample_to)] if sample_to else list(dict.fromkeys([*original, *mail["cc"], *mail["bcc"]]))
    return msg.as_bytes(), recipients


def new_message_id(address):
    return f"<{uuid4().hex}@{email(address).split('@')[1]}>"


class NotSubmitted(Exception):
    pass


class RetryableNotSubmitted(NotSubmitted):
    pass


class SubmissionUnknown(Exception):
    pass


@contextmanager
def smtp_session(account, password, *, context=TLS, timeout=15, local_hostname=None):
    server = None
    try:
        args = account["smtp_host"], int(account["smtp_port"])
        if account["smtp_mode"] == "tls":
            server = smtplib.SMTP_SSL(*args, context=context, timeout=timeout, local_hostname=local_hostname)
        else:
            server = smtplib.SMTP(*args, timeout=timeout, local_hostname=local_hostname)
            server.ehlo()
            server.starttls(context=context)
        server.ehlo()
        server.login(account["username"], password)
        yield server
    finally:
        if server:
            try:
                server.close()
            except OSError:
                pass


def smtp_submit(account, password, recipients, payload, *, before_data=None, context=TLS):
    entered_data = False
    try:
        with smtp_session(account, password, context=context) as server:
            smtp_envelope(server, account, recipients)
            if before_data:
                before_data()
            entered_data = True
            code, _ = server.data(payload)
        if code != 250:
            if 400 <= code < 600:
                raise NotSubmitted(f"SMTP 明确拒绝邮件正文 ({code})")
            raise SubmissionUnknown(f"SMTP 返回非预期提交响应 ({code})")
    except smtplib.SMTPDataError as exc:
        raise NotSubmitted(f"SMTP 明确拒绝邮件正文 ({exc.smtp_code})") from exc
    except (OSError, smtplib.SMTPException, UnicodeError) as exc:
        timed_out = isinstance(exc, TimeoutError) or isinstance(exc.__context__, TimeoutError)
        disconnected = isinstance(exc, smtplib.SMTPServerDisconnected)
        if entered_data:
            if timed_out:
                raise SubmissionUnknown("SMTP 等待提交结果超时，请按 Message-ID 核对已发送") from exc
            raise SubmissionUnknown("提交后连接中断，需要从已发送对账") from exc
        if timed_out or disconnected:
            detail = "超时" if timed_out else "断开"
            raise RetryableNotSubmitted(f"SMTP 在提交正文前{detail}") from exc
        raise NotSubmitted(f"发件连接或登录失败 ({type(exc).__name__})") from exc


def smtp_envelope(server, account, recipients):
    if server.mail(account["address"])[0] != 250:
        raise NotSubmitted("SMTP 拒绝发件账号")
    for recipient in recipients:
        code, _ = server.rcpt(recipient)
        if code not in (250, 251, 252):
            raise NotSubmitted(f"SMTP 收件人检查拒绝 ({code})，整封未提交")


def quoted_imap(value):
    # RFC 3501 modified UTF-7 for non-ASCII mailbox names.
    from base64 import b64encode
    chunks = re.findall(r"[\x20-\x7e]+|[^\x20-\x7e]+", value)
    converted = "".join(
        chunk.replace("&", "&-") if chunk.isascii() else
        "&" + b64encode(chunk.encode("utf-16-be")).decode().rstrip("=").replace("/", ",") + "-"
        for chunk in chunks
    )
    return '"' + converted.replace("\\", "\\\\").replace('"', '\\"') + '"'


class Mailbox:
    def __init__(self, account, password, *, context=TLS):
        self.account, self.password = account, password
        self.context = context

    @contextmanager
    def open(self):
        connection = imaplib.IMAP4_SSL(self.account["imap_host"], int(self.account["imap_port"]), ssl_context=self.context, timeout=15)
        try:
            connection.login(self.account["username"], self.password)
            yield connection
        finally:
            try:
                connection.logout()
            except (OSError, imaplib.IMAP4.error):
                connection.shutdown()

    def select(self, conn, folder):
        status, _ = conn.select(quoted_imap(folder), readonly=True)
        if status != "OK":
            raise ValueError("无法打开 IMAP 文件夹，请检查设置")

    def probe(self):
        with self.open() as conn:
            self.select(conn, self.account["sent_folder"])
            self.select(conn, "INBOX")

    def discover_sent(self):
        with self.open() as conn:
            self.select(conn, "INBOX")
            folder = sent_folder(conn)
            if not folder:
                raise ValueError("IMAP 登录成功，已发送文件夹需手动填写 Foxmail 对应的服务器文件夹名")
            self.select(conn, folder)
            return folder

    def sent_matches(self, mid, expected):
        with self.open() as conn:
            self.select(conn, self.account["sent_folder"])
            ids = search(conn, "HEADER", "Message-ID", quoted_imap(mid))
            found = []
            for uid in ids:
                parsed = fetch(conn, uid, "(BODY.PEEK[])")
                if parsed.get("Message-ID") == mid:
                    found.append(parsed)
            return len(found), len(found) == 1 and content_key(found[0]) == content_key(parse(expected))

    def append(self, payload):
        with self.open() as conn:
            status, _ = conn.append(quoted_imap(self.account["sent_folder"]), r"\Seen", None, payload)
            if status != "OK":
                raise ValueError("IMAP 未确认保存已发送副本")

    def inbox(self, prior, since, *, headers_only=False):
        with self.open() as conn:
            self.select(conn, "INBOX")
            _, validity = conn.response("UIDVALIDITY")
            validity = (validity[0] or b"").decode() if validity else ""
            if not validity.isdigit():
                raise ValueError("IMAP 未提供可确认的收件箱版本")
            last = prior[1] if prior and prior[0] == validity else 0
            criteria = ("UID", f"{last + 1}:*") if last else ("SINCE", imap_day(since))
            ids = sorted(uid for uid in search(conn, *criteria) if uid > last)
            for uid in ids:
                parsed = fetch(conn, uid, INBOX_HEADERS)
                if not headers_only and parsed.get_content_type() == "multipart/report":
                    parsed = fetch(conn, uid, "(BODY.PEEK[])")
                yield (validity, uid), parsed

INBOX_HEADERS = "(BODY.PEEK[HEADER.FIELDS (FROM TO MESSAGE-ID IN-REPLY-TO REFERENCES AUTO-SUBMITTED CONTENT-TYPE SUBJECT DATE)])"


def imap_day(value):
    return f'{value.day:02d}-{"Jan Feb Mar Apr May Jun Jul Aug Sep Oct Nov Dec".split()[value.month - 1]}-{value.year}'


def link_sample_reply(msg, samples, account):
    refs, kind, sender, _ = relation(msg)
    if refs or kind != "reply" or not MESSAGE_ID.fullmatch(str(msg.get("Message-ID", ""))):
        return None
    addressees = {addr.lower() for _, addr in getaddresses(msg.get_all("To", []))}
    if account not in addressees:
        return None
    subject = re.sub(r"^(?:(?:re|回复)\s*[:：]\s*)+", "", str(msg.get("Subject", "")).strip(), flags=re.I)
    if not subject.startswith("[TEST SAMPLE] "):
        return None
    try:
        date = parsedate_to_datetime(str(msg.get("Date", "")))
        if date.tzinfo is None:
            return None
    except (ValueError, TypeError, OverflowError):
        return None
    matches = []
    for sample in samples:
        sent = parse(sample["payload"])
        attempted = datetime.fromisoformat(sample["attempted"])
        if sender == sample["recipient"] and subject == str(sent.get("Subject")) and timedelta(0) <= date - attempted <= timedelta(days=7):
            matches.append(sample)
    return matches[0] if len(matches) == 1 else None


def search(conn, *criteria):
    status, data = conn.uid("SEARCH", None, *criteria)
    if status != "OK":
        raise ValueError("IMAP 查找失败")
    return [int(uid) for uid in (data[0] or b"").split()]


def sent_folder(conn):
    status, folders = conn.list()
    if status != "OK":
        raise ValueError("已连接 IMAP，服务器未返回文件夹列表")
    tagged, named = [], []
    for line in folders:
        if not isinstance(line, bytes):
            continue
        match = re.fullmatch(rb'\(([^)]*)\) (?:"[^"]*"|NIL) (.+)', line)
        if not match or b"\\noselect" in match[1].lower():
            continue
        try:
            name = decode_imap(match[2])
        except (UnicodeError, ValueError):
            continue
        if b"\\sent" in match[1].lower().split():
            tagged.append(name)
        if name.casefold() in {"sent", "sent messages", "sent items", "已发送", "已发送邮件"}:
            named.append(name)
    possibilities = list(dict.fromkeys(tagged or named))
    return possibilities[0] if len(possibilities) == 1 else ""


def decode_imap(value):
    from base64 import b64decode
    if value.startswith(b'"') and value.endswith(b'"'):
        value = re.sub(rb'\\(.)', rb'\1', value[1:-1])
    def decode(match):
        section = match[1].encode("ascii").replace(b",", b"/")
        if not section:
            return "&"
        return b64decode(section + b"=" * (-len(section) % 4)).decode("utf-16-be")
    return re.sub(r"&([^&-]*)-", decode, value.decode("utf-8"))


def fetch(conn, uid, fields):
    status, data = conn.uid("FETCH", str(uid), fields)
    for element in data:
        if status == "OK" and isinstance(element, tuple):
            return parse(element[1])
    raise ValueError("IMAP 邮件读取失败，请重试核对")


def parse(raw):
    return BytesParser(policy=policy.default).parsebytes(raw)


def content_key(msg):
    def address(field):
        return tuple(addr.casefold() for _, addr in getaddresses(msg.get_all(field, [])))
    def body(preference):
        part = msg.get_body(preferencelist=(preference,))
        return "" if part is None else part.get_content().replace("\r\n", "\n").rstrip()
    return address("From"), address("To"), address("Cc"), str(msg.get("Subject")), body("plain"), body("html")


def relation(msg):
    """Extract references from ordinary replies and RFC delivery reports."""
    refs = MESSAGE_ID.findall(" ".join(str(msg.get(field, "")) for field in ("In-Reply-To", "References")))
    bounce = msg.get_content_type() == "multipart/report" and msg.get_param("report-type") == "delivery-status"
    failed = {}
    if bounce:
        for part in msg.walk():
            if part.get_content_type() in {"message/rfc822", "message/delivery-status", "text/rfc822-headers"}:
                blocks = part.get_payload()
                if isinstance(blocks, str):
                    blocks = [parse(blocks.encode())]
                for data in blocks:
                    refs.extend(MESSAGE_ID.findall(str(data.get("Original-Message-ID", ""))))
                    if part.get_content_type() != "message/delivery-status":
                        refs.extend(MESSAGE_ID.findall(str(data.get("Message-ID", ""))))
                    else:
                        action = str(data.get("Action", "")).strip().casefold()
                        status = str(data.get("Status", "")).strip()
                        if action == "failed" or (not action and status.startswith("5.")):
                            address = str(data.get("Original-Recipient") or data.get("Final-Recipient", ""))
                            address = address.partition(";")[2].strip().lower()
                            if address:
                                failed[address] = status
        if not failed:
            return [], "", "", {}
    elif str(msg.get("Auto-Submitted", "no")).casefold() != "no":
        return [], "", "", {}
    addresses = getaddresses(msg.get_all("From", []))
    sender = addresses[0][1].lower() if len(addresses) == 1 else ""
    return list(dict.fromkeys(refs)), "bounce" if bounce else "reply", sender, failed

