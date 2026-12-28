"""Authenticated, bounded IMAP/SMTP for private employee mailboxes.

SMTP acknowledgement is separate from saving Sent: callers persist the result
before attempting IMAP APPEND, and never blindly repeat an ambiguous delivery.
"""

from __future__ import annotations

import asyncio
import base64
import imaplib
import re
import smtplib
import ssl
import time
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Any, Protocol

from app.config import get_settings
from app.mail.diagnostics import IMAP_PORTS, SMTP_PORTS, MailProblem

MAX_MESSAGE_BYTES = 32 * 1024 * 1024
MAX_OUTBOUND_BYTES = 30 * 1024 * 1024
PAGE_SIZE = 10
SOCKET_TIMEOUT_SECONDS = 5.0


class AccountSettings(Protocol):
    email: str
    imap_host: str
    imap_port: int
    imap_security: str
    smtp_host: str
    smtp_port: int
    smtp_security: str


class MailTransportError(RuntimeError):
    """Redacted failure safe for durable job records and the account screen."""

    def __init__(self, message: str, problem: MailProblem = MailProblem.SERVER) -> None:
        super().__init__(message)
        self.problem = problem


class MailDeliveryUncertain(MailTransportError):
    """SMTP DATA may have been accepted; manual reconciliation is required."""


class MailIdentityChanged(MailTransportError):
    """The queued operation no longer identifies the remote message safely."""


@dataclass(frozen=True, slots=True)
class RemoteFolder:
    name: str
    display_name: str
    kind: str


@dataclass(frozen=True, slots=True)
class RemoteMessage:
    uid: int
    raw: bytes
    flags: frozenset[str]
    truncated: bool = False


@dataclass(frozen=True, slots=True)
class FolderSnapshot:
    uidvalidity: int
    last_uid: int
    has_more: bool
    messages: tuple[RemoteMessage, ...]
    existing_uids: frozenset[int]
    flags: Mapping[int, frozenset[str]]
    deferred_uids: frozenset[int] = frozenset()


def _quoted(value: str) -> str:
    if any(character in value for character in ("\r", "\n", "\x00")):
        raise MailTransportError("Invalid mailbox value")
    return '"' + value.replace("\\", "\\\\").replace('"', '\\"') + '"'


def _decode_mailbox(value: str) -> str:
    """Decode IMAP modified UTF-7 for presentation; preserve wire names separately."""

    def decode(match: re.Match[str]) -> str:
        token = match.group(1)
        if not token:
            return "&"
        try:
            encoded = token.replace(",", "/")
            return base64.b64decode(encoded + "=" * (-len(encoded) % 4)).decode("utf-16-be")
        except (ValueError, UnicodeError):
            return match.group(0)

    return re.sub(r"&([^-]*)-", decode, value)


def _folder_kind(name: str, flags: str) -> str:
    special = {
        "\\inbox": "inbox",
        "\\sent": "sent",
        "\\drafts": "drafts",
        "\\trash": "trash",
        "\\archive": "archive",
        "\\junk": "spam",
    }
    for flag in flags.casefold().split():
        if flag in special:
            return special[flag]
    leaf = _decode_mailbox(name).replace("/", ".").rsplit(".", 1)[-1].casefold()
    return {
        "inbox": "inbox",
        "sent": "sent",
        "sent items": "sent",
        "sent messages": "sent",
        "отправленные": "sent",
        "drafts": "drafts",
        "черновики": "drafts",
        "trash": "trash",
        "deleted items": "trash",
        "корзина": "trash",
        "archive": "archive",
        "архив": "archive",
        "junk": "spam",
        "spam": "spam",
        "спам": "spam",
    }.get(leaf, "custom")


def parse_folder_line(line: bytes) -> RemoteFolder | None:
    match = re.fullmatch(rb'\(([^)]*)\)\s+(?:"(?:[^"\\]|\\.)*"|NIL)\s+(.+)', line)
    if match is None:
        return None
    flags = match.group(1).decode("ascii", "replace")
    if "\\noselect" in flags.casefold():
        return None
    name = match.group(2).decode("ascii", "surrogateescape")
    if name.startswith('"') and name.endswith('"'):
        name = re.sub(r"\\(.)", r"\1", name[1:-1])
    if not name:
        return None
    return RemoteFolder(name, _decode_mailbox(name), _folder_kind(name, flags))


def _ok(response: tuple[str, Any], problem: MailProblem = MailProblem.SERVER) -> Any:
    if response[0] != "OK":
        raise MailTransportError("Mail server rejected the operation", problem)
    return response[1]


def _uidvalidity(client: imaplib.IMAP4) -> int:
    _, data = client.response("UIDVALIDITY")
    try:
        return int(data[0])
    except (IndexError, TypeError, ValueError):
        raise MailTransportError("Mail folder has no valid UIDVALIDITY") from None


def _search(client: imaplib.IMAP4, *criteria: str) -> list[int]:
    data = _ok(client.uid("SEARCH", *criteria), MailProblem.SEARCH)
    # imaplib uses [None] for a missing untagged reply, [b""] for an empty folder.
    # A missing reply must never be interpreted as permission to clear the cache.
    if not data or not all(isinstance(line, bytes) for line in data):
        raise MailTransportError("Missing SEARCH response", MailProblem.SEARCH)
    try:
        return [int(value) for line in data for value in line.split()]
    except ValueError:
        raise MailTransportError("Invalid SEARCH response", MailProblem.SEARCH) from None


def _fetch_visible(
    client: imaplib.IMAP4,
    uids: list[int],
    fields: str,
    visible: set[int],
    deleted: set[int],
) -> list[Any]:
    sequence = ",".join(map(str, uids))
    response = client.uid("FETCH", sequence, fields)
    if response[0] == "OK" and any(response[1]):
        if "BODY.PEEK" not in fields:
            return list(response[1])
        requested = []
        for index, item in enumerate(response[1]):
            if not isinstance(item, tuple) or len(item) != 2:
                continue
            header, body = item
            if not isinstance(header, bytes) or not isinstance(body, bytes):
                continue
            # imaplib splits a literal from its trailing attributes. Only a
            # space-prefixed continuation belongs to this FETCH. An unsolicited
            # flag update starts with a new message sequence number.
            if header.endswith(b"}") and index + 1 < len(response[1]):
                tail = response[1][index + 1]
                if isinstance(tail, bytes) and tail.startswith(b" "):
                    header += tail
            match = re.search(rb"\bUID (\d+)\b", header, re.I)
            if match and int(match.group(1)) in uids:
                requested.append((header, body))
        if requested:
            return requested
        response = ("OK", [None])
    # Another client may have moved or deleted a message since SEARCH. Only
    # suppress a rejection after verifying the UID disappeared or was flagged.
    present = set(_search(client, "UID", sequence))
    if present:
        deleted.update(_search(client, "UID", sequence, "DELETED"))
    remaining = [uid for uid in uids if uid in present and uid not in deleted]
    visible.difference_update(set(uids).difference(remaining))
    if not remaining:
        return []
    if len(remaining) < len(uids):
        response = client.uid("FETCH", ",".join(map(str, remaining)), fields)
    data = _ok(response, MailProblem.FETCH)
    if not any(data):
        raise MailTransportError(
            "Mail server returned an empty FETCH for an existing UID", MailProblem.FETCH
        )
    return list(data)


def _flags(header: bytes) -> frozenset[str]:
    standard = {rb"\deleted": r"\Deleted", rb"\seen": r"\Seen", rb"\flagged": r"\Flagged"}
    return frozenset(
        standard.get(value.lower(), value.decode("ascii", "replace"))
        for value in imaplib.ParseFlags(header)
    )


def _close_imap(client: imaplib.IMAP4) -> None:
    # CLOSE implicitly expunges *all* deleted messages and is intentionally avoided.
    try:
        client.logout()
    except (OSError, imaplib.IMAP4.error):
        try:
            client.shutdown()
        except (OSError, imaplib.IMAP4.error):
            pass


class MailTransport:
    def __init__(
        self,
        *,
        max_concurrency: int = 4,
        imap_factory: Callable[..., imaplib.IMAP4] = imaplib.IMAP4,
        imap_ssl_factory: Callable[..., imaplib.IMAP4_SSL] = imaplib.IMAP4_SSL,
        smtp_factory: Callable[..., smtplib.SMTP] = smtplib.SMTP,
        smtp_ssl_factory: Callable[..., smtplib.SMTP_SSL] = smtplib.SMTP_SSL,
        allowed_hosts: tuple[str, ...] | None = None,
    ) -> None:
        if not 1 <= max_concurrency <= 4:
            raise ValueError("Mail concurrency must be between one and four")
        self._slots = asyncio.Semaphore(max_concurrency)
        self._imap_factory = imap_factory
        self._imap_ssl_factory = imap_ssl_factory
        self._smtp_factory = smtp_factory
        self._smtp_ssl_factory = smtp_ssl_factory
        self._active: set[asyncio.Task[Any]] = set()
        self._allowed_hosts = frozenset(
            host.casefold().rstrip(".")
            for host in (
                get_settings().mail_allowed_hosts if allowed_hosts is None else allowed_hosts
            )
        )

    def _validate_host(self, host: str) -> None:
        if host.casefold().rstrip(".") not in self._allowed_hosts:
            raise MailTransportError(
                "Mail host is not allowed by the administrator", MailProblem.HOST
            )

    async def _run[T](self, callback: Callable[[], T]) -> T:
        await self._slots.acquire()
        task = asyncio.create_task(asyncio.to_thread(callback))
        self._active.add(task)

        def done(completed: asyncio.Task[Any]) -> None:
            self._active.discard(completed)
            self._slots.release()
            # A job cancellation must not release admission while the socket thread
            # is still alive. Retrieve late failures without logging server details.
            if not completed.cancelled():
                completed.exception()

        task.add_done_callback(done)
        try:
            return await asyncio.shield(task)
        except (MailTransportError, asyncio.CancelledError):
            raise
        except TimeoutError:
            raise MailTransportError("Mail operation timed out", MailProblem.TIMEOUT) from None
        except (ssl.SSLError, smtplib.SMTPNotSupportedError):
            raise MailTransportError("Secure connection failed", MailProblem.TLS) from None
        except smtplib.SMTPAuthenticationError:
            raise MailTransportError("SMTP login rejected", MailProblem.SMTP_LOGIN) from None
        except (OSError, ValueError, imaplib.IMAP4.error):
            raise MailTransportError("Mail server connection failed", MailProblem.NETWORK) from None

    def _imap(self, account: AccountSettings, credentials: Mapping[str, str]) -> imaplib.IMAP4:
        # Incoming sync must work even if the outbound port was misconfigured.
        self._validate_host(account.imap_host)
        if IMAP_PORTS.get(account.imap_security) != account.imap_port:
            raise MailTransportError("Unsupported encrypted IMAP port", MailProblem.IMAP_PORT)
        if account.imap_security == "ssl":
            client: imaplib.IMAP4 = self._imap_ssl_factory(
                account.imap_host,
                account.imap_port,
                timeout=SOCKET_TIMEOUT_SECONDS,
                ssl_context=ssl.create_default_context(),
            )
        elif account.imap_security == "starttls":
            client = self._imap_factory(
                account.imap_host,
                account.imap_port,
                timeout=SOCKET_TIMEOUT_SECONDS,
            )
            try:
                _ok(client.starttls(ssl_context=ssl.create_default_context()))
            except BaseException:
                _close_imap(client)
                raise
        else:
            raise MailTransportError("Encrypted IMAP connection is required")
        try:
            try:
                _ok(
                    client.login(credentials["username"], credentials["password"]),
                    MailProblem.IMAP_LOGIN,
                )
            except imaplib.IMAP4.abort:
                raise
            except imaplib.IMAP4.error:
                raise MailTransportError("IMAP login rejected", MailProblem.IMAP_LOGIN) from None
        except BaseException:
            _close_imap(client)
            raise
        return client

    def _smtp(self, account: AccountSettings, credentials: Mapping[str, str]) -> smtplib.SMTP:
        self._validate_host(account.smtp_host)
        if SMTP_PORTS.get(account.smtp_security) != account.smtp_port:
            raise MailTransportError("Unsupported encrypted SMTP port", MailProblem.SMTP_PORT)
        if account.smtp_security == "ssl":
            client: smtplib.SMTP = self._smtp_ssl_factory(
                account.smtp_host,
                account.smtp_port,
                timeout=SOCKET_TIMEOUT_SECONDS,
                context=ssl.create_default_context(),
            )
        elif account.smtp_security == "starttls":
            client = self._smtp_factory(
                account.smtp_host,
                account.smtp_port,
                timeout=SOCKET_TIMEOUT_SECONDS,
            )
        else:
            raise MailTransportError("Encrypted SMTP connection is required")
        try:
            client.ehlo()
            if account.smtp_security == "starttls":
                client.starttls(context=ssl.create_default_context())
                client.ehlo()
            client.login(credentials["username"], credentials["password"])
        except BaseException:
            client.close()
            raise
        return client

    async def check(self, account: AccountSettings, credentials: Mapping[str, str]) -> None:
        def check_sync() -> None:
            imap = self._imap(account, credentials)
            _close_imap(imap)
            smtp = self._smtp(account, credentials)
            smtp.close()

        await self._run(check_sync)

    async def folders(
        self,
        account: AccountSettings,
        credentials: Mapping[str, str],
    ) -> tuple[RemoteFolder, ...]:
        def list_sync() -> tuple[RemoteFolder, ...]:
            client = self._imap(account, credentials)
            try:
                lines = _ok(client.list(), MailProblem.FOLDERS)
                folders = [parse_folder_line(line) for line in lines if isinstance(line, bytes)]
                return tuple(folder for folder in folders if folder is not None)
            finally:
                _close_imap(client)

        return await self._run(list_sync)

    async def sync_folder(
        self,
        account: AccountSettings,
        credentials: Mapping[str, str],
        *,
        path: str,
        uidvalidity: int | None,
        last_uid: int,
        sync_days: int,
        known_uids: tuple[int, ...] = (),
        flags_offset: int = 0,
        deferred_uids: frozenset[int] = frozenset(),
    ) -> FolderSnapshot:
        def sync() -> FolderSnapshot:
            started = time.monotonic()
            client = self._imap(account, credentials)
            try:
                _ok(client.select(_quoted(path), readonly=True), MailProblem.SELECT)
                current_validity = _uidvalidity(client)
                same_folder = current_validity == uidvalidity
                cursor = last_uid if same_folder else 0
                cached = known_uids if same_folder else ()
                pending = deferred_uids if same_folder else frozenset()
                visible = set(_search(client, "ALL"))
                if cursor:
                    incoming = {uid for uid in visible if uid > cursor}
                else:
                    date = datetime.now(UTC) - timedelta(days=sync_days)
                    month = (
                        "Jan",
                        "Feb",
                        "Mar",
                        "Apr",
                        "May",
                        "Jun",
                        "Jul",
                        "Aug",
                        "Sep",
                        "Oct",
                        "Nov",
                        "Dec",
                    )[date.month - 1]
                    since = f"{date.day:02d}-{month}-{date.year}"
                    incoming = visible.intersection(_search(client, "SINCE", since))
                deleted = visible.intersection(_search(client, "DELETED"))
                visible.difference_update(deleted)
                # A removed \Deleted flag can reveal an old UID below our cursor.
                # Only revisit previously cached messages or ones in the import window.
                restored = pending.intersection(visible).difference(cached)
                candidates = sorted(incoming.difference(deleted) | restored)
                selected = candidates[:PAGE_SIZE]
                flags: dict[int, frozenset[str]] = {}
                # Fetch metadata for a bounded rotating portion of already cached
                # messages; BODY.PEEK never marks a letter read as a sync side effect.
                known = [
                    uid
                    for uid in cached[flags_offset : flags_offset + 100]
                    if uid in visible and uid not in selected
                ]
                if known:
                    data = _fetch_visible(client, known, "(UID FLAGS)", visible, deleted)
                    for item in data:
                        header = item[0] if isinstance(item, tuple) else item
                        if isinstance(header, bytes) and (
                            match := re.search(rb"UID (\d+)", header)
                        ):
                            uid = int(match.group(1))
                            flags[uid] = _flags(header)
                            if r"\Deleted" in flags[uid]:
                                visible.discard(uid)
                                deleted.add(uid)
                messages: list[RemoteMessage] = []
                processed: list[int] = []
                for uid in selected:
                    if time.monotonic() - started >= 15.0:
                        break
                    size_data = _fetch_visible(client, [uid], "(RFC822.SIZE)", visible, deleted)
                    if uid not in visible:
                        processed.append(uid)
                        continue
                    size_header = b" ".join(item for item in size_data if isinstance(item, bytes))
                    match = re.search(rb"RFC822.SIZE (\d+)", size_header)
                    truncated = match is not None and int(match.group(1)) > MAX_MESSAGE_BYTES
                    fields = (
                        "(UID FLAGS BODY.PEEK[HEADER.FIELDS "
                        "(FROM TO CC SUBJECT DATE MESSAGE-ID IN-REPLY-TO REFERENCES)])"
                        if truncated
                        else "(UID FLAGS BODY.PEEK[])"
                    )
                    data = _fetch_visible(client, [uid], fields, visible, deleted)
                    for item in data:
                        if isinstance(item, tuple) and isinstance(item[1], bytes):
                            header, raw = item
                            message_flags = _flags(header)
                            if r"\Deleted" in message_flags:
                                visible.discard(uid)
                                deleted.add(uid)
                            elif len(raw) <= MAX_MESSAGE_BYTES:
                                messages.append(RemoteMessage(uid, raw, message_flags, truncated))
                            else:
                                raise MailTransportError("Oversized FETCH", MailProblem.FETCH)
                            break
                    processed.append(uid)
                # Drop expunged UIDs. Keep undeleted messages beyond this page on
                # the retry list until we have actually read their bodies.
                deferred = deleted.intersection(cached)
                deferred.update(deleted.intersection(incoming))
                deferred.update(deleted.intersection(pending))
                deferred.update(restored.intersection(visible).difference(processed))
                has_more = len(candidates) > len(processed)
                next_uid = max(cursor, max(processed if has_more else incoming, default=0))
                return FolderSnapshot(
                    current_validity,
                    next_uid,
                    has_more,
                    tuple(messages),
                    frozenset(visible),
                    flags,
                    frozenset(deferred),
                )
            finally:
                _close_imap(client)

        return await self._run(sync)

    async def send(
        self,
        account: AccountSettings,
        credentials: Mapping[str, str],
        *,
        raw: bytes,
        recipients: tuple[str, ...],
    ) -> None:
        if len(raw) > MAX_OUTBOUND_BYTES:
            raise MailTransportError("Message exceeds the 30 MB sending limit")

        def send_sync() -> None:
            started = time.monotonic()

            def require_budget() -> None:
                if time.monotonic() - started >= 15.0:
                    raise MailTransportError("SMTP operation deadline reached before delivery")

            # Errors before DATA are safe to retry. Disconnects after DATA starts
            # cannot establish whether delivery happened and must never auto resend.
            client = self._smtp(account, credentials)
            try:
                require_budget()
                code, _ = client.mail(account.email)
                if code != 250:
                    raise MailTransportError("SMTP sender was rejected")
                for recipient in recipients:
                    require_budget()
                    code, _ = client.rcpt(recipient)
                    if code not in (250, 251):
                        raise MailTransportError("SMTP recipient was rejected")
                require_budget()
                try:
                    code, _ = client.data(raw)
                except (OSError, smtplib.SMTPException):
                    raise MailDeliveryUncertain("SMTP delivery result is uncertain") from None
                if code != 250:
                    raise MailTransportError("SMTP message was rejected")
            finally:
                try:
                    client.close()
                except OSError:
                    pass

        await self._run(send_sync)

    async def append_sent(
        self,
        account: AccountSettings,
        credentials: Mapping[str, str],
        *,
        path: str,
        raw: bytes,
        message_id: str,
    ) -> None:
        def append() -> None:
            client = self._imap(account, credentials)
            try:
                _ok(client.select(_quoted(path), readonly=True), MailProblem.SELECT)
                if not _search(client, "HEADER", "Message-ID", _quoted(message_id)):
                    _ok(client.append(_quoted(path), r"(\Seen)", None, raw))
            finally:
                _close_imap(client)

        await self._run(append)

    async def action(
        self,
        account: AccountSettings,
        credentials: Mapping[str, str],
        *,
        path: str,
        uid: int,
        uidvalidity: int,
        is_read: bool,
        is_starred: bool,
        target_path: str | None = None,
        message_id: str | None = None,
    ) -> None:
        def apply() -> None:
            client = self._imap(account, credentials)
            try:
                _ok(client.select(_quoted(path), readonly=False))
                if _uidvalidity(client) != uidvalidity:
                    raise MailIdentityChanged("Folder identity changed; synchronize before editing")
                if uid not in _search(client, "UID", str(uid)):
                    if target_path and target_path != path and message_id:
                        _ok(client.select(_quoted(target_path), readonly=True))
                        if _search(client, "HEADER", "Message-ID", _quoted(message_id)):
                            return  # The previous MOVE completed before its reply was lost.
                    raise MailIdentityChanged("Message was removed or moved by another mail client")
                for flag, desired in ((r"\Seen", is_read), (r"\Flagged", is_starred)):
                    _ok(
                        client.uid(
                            "STORE",
                            str(uid),
                            "+FLAGS.SILENT" if desired else "-FLAGS.SILENT",
                            f"({flag})",
                        )
                    )
                if target_path and target_path != path:
                    capabilities = {
                        (cap.decode("ascii") if isinstance(cap, bytes) else cap).upper()
                        for cap in client.capabilities
                    }
                    if "MOVE" in capabilities:
                        _ok(client.uid("MOVE", str(uid), _quoted(target_path)))
                    else:
                        # COPY/EXPUNGE fallback cannot be made safe after lost replies:
                        # require UIDPLUS for targeted expunge, and a stable Message-ID
                        # to discover an already copied message before retrying.
                        if "UIDPLUS" not in capabilities or not message_id:
                            raise MailTransportError(
                                "Mail server does not support safe message moves"
                            )
                        _ok(client.select(_quoted(target_path), readonly=True))
                        copied = bool(_search(client, "HEADER", "Message-ID", _quoted(message_id)))
                        _ok(client.select(_quoted(path), readonly=False))
                        if not copied:
                            _ok(client.uid("COPY", str(uid), _quoted(target_path)))
                        _ok(client.uid("STORE", str(uid), "+FLAGS.SILENT", r"(\Deleted)"))
                        _ok(client.uid("EXPUNGE", str(uid)))
            finally:
                _close_imap(client)

        await self._run(apply)
