"""Loopback test servers. Generate a temporary CA and log protocol verbs only."""
import base64
import json
import socketserver
import ssl
import sys
import threading
import time
from datetime import datetime, timedelta, timezone
from email import policy
from email.message import EmailMessage
from email.parser import BytesParser
from email.utils import format_datetime
from pathlib import Path

from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import rsa
from cryptography.x509.oid import NameOID
from ipaddress import ip_address


CODE = "Fixture-Only-Authentication-47"


def certificates(folder):
    now = datetime.now(timezone.utc)
    ca_key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    server_key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    ca_name = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, "Outreach loopback test CA")])
    server_name = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, "Outreach loopback mailbox")])
    common = x509.CertificateBuilder().issuer_name(ca_name).not_valid_before(now - timedelta(minutes=1))
    common = common.not_valid_after(now + timedelta(hours=2))
    ca = common.subject_name(ca_name).public_key(ca_key.public_key()).serial_number(x509.random_serial_number())
    ca = ca.add_extension(x509.BasicConstraints(ca=True, path_length=0), critical=True)
    ca = ca.add_extension(x509.SubjectKeyIdentifier.from_public_key(ca_key.public_key()), critical=False)
    ca = ca.add_extension(x509.KeyUsage(False, False, False, False, False, True, True, False, False), critical=True)
    server = common.subject_name(server_name).public_key(server_key.public_key()).serial_number(x509.random_serial_number())
    server = server.add_extension(x509.BasicConstraints(ca=False, path_length=None), critical=True)
    server = server.add_extension(x509.AuthorityKeyIdentifier.from_issuer_public_key(ca_key.public_key()), critical=False)
    server = server.add_extension(x509.SubjectAlternativeName([x509.IPAddress(ip_address("127.0.0.1"))]), critical=False)
    (folder / "ca.pem").write_bytes(ca.sign(ca_key, hashes.SHA256()).public_bytes(serialization.Encoding.PEM))
    cert, key = folder / "server.pem", folder / "server.key"
    cert.write_bytes(server.sign(ca_key, hashes.SHA256()).public_bytes(serialization.Encoding.PEM))
    key.write_bytes(server_key.private_bytes(serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8,
                                            serialization.NoEncryption()))
    context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    context.load_cert_chain(cert, key)
    key.unlink()
    return context


class Server(socketserver.ThreadingTCPServer):
    daemon_threads = True

    def __init__(self, protocol, tls, trace, implicit=True):
        self.protocol, self.tls, self.trace, self.implicit = protocol, tls, trace, implicit
        self.gate = threading.Lock()
        super().__init__(("127.0.0.1", 0), Handler)

    def record(self, verb):
        with self.gate, self.trace.open("a", encoding="ascii") as stream:
            stream.write(self.protocol + " " + verb + "\n")


class MailState:
    def __init__(self, folder):
        self.lock = threading.Lock()
        self.sent = []
        self.replies = []
        self.deliveries = folder / "deliveries.jsonl"
        self.deliveries.touch()

    def deliver(self, recipients, payload):
        msg = BytesParser(policy=policy.default).parsebytes(payload)
        with self.lock, self.deliveries.open("a", encoding="utf-8") as output:
            output.write(json.dumps({"recipients": recipients, "subject": str(msg["Subject"])}) + "\n")
            if recipients == ["receiver@example.test"]:
                response = EmailMessage()
                response["Message-ID"] = "<fixture-reply@example.test>"
                response["In-Reply-To"] = msg["Message-ID"]
                response["From"], response["To"] = recipients[0], str(msg["From"])
                response["Subject"] = "Re: " + str(msg["Subject"])
                response["Date"] = format_datetime(datetime.now(timezone.utc))
                self.replies.append(response.as_bytes(policy=policy.SMTP))


class Handler(socketserver.BaseRequestHandler):
    def handle(self):
        self.sock = self.request
        self.secure = False
        self.reader = None
        self.user = b""
        self.sock.settimeout(12)
        try:
            if self.server.implicit:
                self.encrypt()
            else:
                self.reader = self.sock.makefile("rb")
            if self.server.protocol == "smtp":
                self.smtp()
            else:
                self.imap()
        except (OSError, ValueError):
            pass
        finally:
            if self.reader:
                self.reader.close()
            self.sock.close()

    def encrypt(self):
        if self.reader:
            self.reader.close()
        self.sock = self.server.tls.wrap_socket(self.sock, server_side=True)
        self.reader = self.sock.makefile("rb")
        self.secure = True
        self.server.record("TLS")

    def send(self, line):
        self.sock.sendall(line)

    def smtp(self):
        self.send(b"220 Loopback test SMTP\r\n")
        authenticated = False
        recipients = []
        while line := self.reader.readline(8192):
            verb = line.split(b" ", 1)[0].strip().upper()
            self.server.record(verb.decode("ascii"))
            if verb == b"EHLO":
                self.send(b"250-Fixture\r\n250 AUTH PLAIN\r\n" if self.secure else b"250-Fixture\r\n250 STARTTLS\r\n")
            elif verb == b"STARTTLS" and not self.secure:
                self.send(b"220 TLS available\r\n")
                self.encrypt()
            elif verb == b"AUTH" and self.secure:
                _, _, encoded = line.split(maxsplit=2)
                _, user, code = base64.b64decode(encoded).split(b"\x00")
                if user.startswith(b"timeout@"):
                    time.sleep(4)
                accepted = code == CODE.encode() and not user.startswith(b"smtp-denied@")
                authenticated = accepted
                self.send(b"235 Accepted\r\n" if accepted else b"535 " + code + b"\r\n")
            elif authenticated and self.server.full and verb == b"MAIL":
                recipients = []
                self.send(b"250 OK\r\n")
            elif authenticated and self.server.full and verb == b"RCPT":
                address = line.strip().split(b"<", 1)[-1].split(b">", 1)[0].decode("ascii")
                if address not in {"receiver@example.test", "customer@qq.com"}:
                    self.send(b"550 Fixture recipient only\r\n")
                else:
                    recipients.append(address)
                    self.send(b"250 OK\r\n")
            elif authenticated and self.server.full and verb == b"DATA" and recipients:
                self.send(b"354 End with dot\r\n")
                chunks = []
                while (row := self.reader.readline(8192)) and row != b".\r\n":
                    chunks.append(row[1:] if row.startswith(b"..") else row)
                if row:
                    self.server.state.deliver(recipients, b"".join(chunks))
                    self.send(b"250 Fixture accepted\r\n")
            else:
                self.send(b"500 Unexpected SMTP verb\r\n")

    def imap(self):
        self.send(b"* OK Loopback test IMAP4rev1\r\n")
        selected = None
        while line := self.reader.readline(8192):
            tag, verb, *args = line.strip().split(None, 2)
            self.server.record(verb.decode("ascii"))
            if verb == b"CAPABILITY":
                self.send(b"* CAPABILITY IMAP4rev1\r\n" + tag + b" OK Capability provided\r\n")
            elif verb == b"LOGIN":
                self.user, password = args[0].split(None, 1)
                accepted = password == b'"' + CODE.encode() + b'"' and not self.user.startswith(b"imap-denied@")
                self.send(tag + (b" OK Authenticated" if accepted else b" NO " + password) + b"\r\n")
            elif verb == b"EXAMINE":
                if args[0] in (b'"INBOX"', b'"Sent Items"', b'"Archive Sent"'):
                    selected = args[0]
                    self.send(b"* 0 EXISTS\r\n* OK [UIDVALIDITY 1] Stable\r\n" + tag + b" OK [READ-ONLY] Checked\r\n")
                else:
                    self.send(tag + b" NO No such folder\r\n")
            elif verb == b"LIST":
                folders = b'* LIST (\\HasNoChildren) "/" "INBOX"\r\n'
                if not self.user.startswith(b"missing@"):
                    folders += b'* LIST (\\Sent) "/" "Sent Items"\r\n'
                self.send(folders + tag + b" OK Listed\r\n")
            elif verb == b"LOGOUT" and self.server.full:
                self.send(b"* BYE Logout\r\n"+tag+b" OK Logout complete\r\n")
                return
            elif verb == b"APPEND" and self.server.full and self.user:
                count = int(args[0].split(b"{")[-1].split(b"}")[0])
                self.send(b"+ Accept fixture literal\r\n")
                payload = self.reader.read(count)
                self.reader.readline()
                with self.server.state.lock:
                    self.server.state.sent.append(payload)
                self.send(tag + b" OK Appended\r\n")
            elif verb == b"UID" and self.server.full and selected:
                operation, query = args[0].split(None, 1)
                with self.server.state.lock:
                    values = list(self.server.state.replies if selected == b'"INBOX"' else self.server.state.sent)
                if operation == b"SEARCH":
                    ids = []
                    for index, value in enumerate(values, 1):
                        if b"Message-ID" not in query or query.split(b'"')[-2] in value:
                            ids.append(str(index).encode())
                    self.send(b"* SEARCH " + b" ".join(ids) + b"\r\n" + tag + b" OK Search complete\r\n")
                elif operation == b"FETCH":
                    uid = int(query.split(None, 1)[0])
                    payload = values[uid - 1]
                    self.send(f"* {uid} FETCH (UID {uid} BODY[] {{{len(payload)}}}\r\n".encode() +
                              payload + b")\r\n" + tag + b" OK Fetch complete\r\n")
            else:
                self.send(tag + b" BAD Unexpected IMAP verb\r\n")


if __name__ == "__main__":
    folder = Path(sys.argv[1])
    folder.mkdir()
    context = certificates(folder)
    trace = folder / "verbs.txt"
    trace.touch()
    servers = {protocol: Server(protocol, context, trace, protocol != "starttls")
               for protocol in ("smtp", "starttls", "imap")}
    servers["starttls"].protocol = "smtp"
    state = MailState(folder)
    for server in servers.values():
        server.full = "--full" in sys.argv[2:]
        server.state = state
        threading.Thread(target=server.serve_forever, daemon=True).start()
    ready = folder / "ready.tmp"
    ready.write_text(json.dumps({name: server.server_address[1] for name, server in servers.items()}))
    ready.replace(folder / "ready.json")
    threading.Event().wait()
