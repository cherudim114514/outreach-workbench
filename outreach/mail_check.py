"""One-time encrypted authentication and read-only IMAP mailbox checks."""
import imaplib
import smtplib
import socket
import ssl
from contextlib import suppress

from . import mail, planning

PRESETS = {
    "aliyun": dict(smtp_host="smtp.qiye.aliyun.com", smtp_port=465, smtp_mode="tls",
                   imap_host="imap.qiye.aliyun.com", imap_port=993),
    "qq": dict(smtp_host="smtp.qq.com", smtp_port=465, smtp_mode="tls",
               imap_host="imap.qq.com", imap_port=993),
}

class CheckIMAP(imaplib.IMAP4_SSL):
    # The standard client otherwise keeps recent commands, including LOGIN, in its debug buffer.
    def _log(self, line):
        pass


def connection_fields(data):
    def value(key):
        item = data.get(key, "")
        if not isinstance(item, str) or len(item) > 254:
            raise ValueError("请核对邮箱地址和连接设置。")
        return item.strip()

    provider = value("provider")
    if provider in PRESETS:
        servers = PRESETS[provider].copy()
    elif provider == "custom":
        servers = {key: value(key) for key in PRESETS["aliyun"]}
        for key in ("smtp_port", "imap_port"):
            if not servers[key].isascii() or not servers[key].isdigit() or not 1 <= int(servers[key]) <= 65535:
                raise ValueError(f"请填写有效的 {key[:4].upper()} 加密端口。")
            servers[key] = int(servers[key])
    else:
        raise ValueError("请选择邮箱服务商。")
    address = planning.email(value("address"))
    account = dict(servers, address=address, provider=provider, username=value("username") if provider == "custom" else "")
    account["username"] = account["username"] or address
    account["sent_folder"] = value("sent_folder")
    if not account["username"].isascii() or any(ord(c) < 32 or ord(c) == 127 for c in account["username"]):
        raise ValueError("请填写服务商提供的邮箱登录名。")
    mail.validate_connection(account, allow_missing_sent=True)
    return account


def issue(exc, protocol):
    # Mail servers can echo login data. Return only fixed messages.
    if isinstance(exc, TimeoutError) or isinstance(exc.__context__, TimeoutError):
        return "登录或连接超时。请核对服务器、加密方式和端口，稍后重试。"
    if isinstance(exc, ssl.SSLCertVerificationError):
        return "证书校验未通过。请核对服务器域名，并联系邮箱管理员。"
    if isinstance(exc, (ssl.SSLError, smtplib.SMTPNotSupportedError)):
        return "加密连接未建立。请按服务商资料核对加密方式和端口。"
    if isinstance(exc, socket.gaierror):
        return "找不到服务器地址。请核对服务商选择或自定义地址。"
    if isinstance(exc, smtplib.SMTPAuthenticationError):
        return "服务器拒绝登录。请核对账号和客户端授权码，并确认已启用 SMTP。"
    if isinstance(exc, imaplib.IMAP4.error) and not isinstance(exc, imaplib.IMAP4.abort):
        return "服务器拒绝登录。请核对账号和客户端授权码，并确认已启用 IMAP。"
    return f"未能完成 {protocol} 登录。请核对服务器、端口及客户端访问权限。"


def check(account, password, *, context=mail.TLS, timeout=10):
    result = {"smtp": {"status": "failed"}, "imap": {"status": "failed"},
              "inbox": {"status": "skipped"}, "sent": {"status": "skipped"}}
    try:
        with mail.smtp_session(account, password, context=context, timeout=timeout, local_hostname="[127.0.0.1]"):
            result["smtp"] = {"status": "ok"}
    except (OSError, smtplib.SMTPException, UnicodeError) as exc:
        result["smtp"]["message"] = issue(exc, "SMTP")

    conn = None
    try:
        conn = CheckIMAP(account["imap_host"], int(account["imap_port"]), ssl_context=context, timeout=timeout)
        conn.login(account["username"], password)
        result["imap"] = {"status": "ok"}
        result["inbox"] = examine(conn, "INBOX")
        try:
            folder = account["sent_folder"] or mail.sent_folder(conn)
        except (ValueError, OSError, imaplib.IMAP4.error) as exc:
            message = "读取目录列表超时，请稍后重试。" if isinstance(exc, TimeoutError) else (
                "未取得目录列表。可在目录选项填入服务器上的实际目录名后重试。")
            result["sent"] = {"status": "failed", "message": message}
        else:
            result["sent"] = examine(conn, folder) if folder else {
                "status": "failed", "message": "未识别到唯一的已发送目录。请在目录选项填入服务器上的实际目录名。"}
            if result["sent"]["status"] == "ok":
                result["sent_folder"] = folder
    except (OSError, imaplib.IMAP4.error, UnicodeError) as exc:
        result["imap"]["message"] = issue(exc, "IMAP")
    finally:
        if conn is not None:
            with suppress(OSError, imaplib.IMAP4.error):
                conn.shutdown()
    return result


def examine(conn, folder):
    try:
        status, _ = conn.select(mail.quoted_imap(folder), readonly=True)
        if status == "OK":
            return {"status": "ok"}
    except TimeoutError:
        return {"status": "failed", "message": "目录检查超时，请稍后重试。"}
    except (OSError, imaplib.IMAP4.error, UnicodeError):
        pass
    return {"status": "failed", "message": "目录未能以只读方式打开。请核对目录名称或邮箱的访问权限。"}
