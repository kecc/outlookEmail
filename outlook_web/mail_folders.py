"""Protocol mailbox names and account-scoped references for the external read API."""
from __future__ import annotations

import base64
import re
from dataclasses import dataclass
from urllib.parse import quote, urlsplit

from itsdangerous import BadData, URLSafeSerializer


class FolderError(Exception):
    def __init__(self, code, status, message):
        self.code = code
        self.status = status
        super().__init__(message)


def reference(secret, kind, account, *parts):
    binding = [str(account.get('id', '')), account['email'].lower()]
    signer = URLSafeSerializer(secret, salt='outlookemail.' + kind)
    return kind + '.' + signer.dumps([binding, *parts])


def read_reference(secret, kind, account, token):
    if token.startswith(kind + '.') and len(token) <= 32768:
        signer = URLSafeSerializer(secret, salt='outlookemail.' + kind)
        try:
            binding, *parts = signer.loads(token[len(kind) + 1:])
            if binding == [str(account.get('id', '')), account['email'].lower()]:
                return parts
        except (BadData, ValueError, TypeError):
            pass
    raise FolderError('INVALID_MAIL_REFERENCE', 400, '引用无效，请使用当前账号列表返回的标识')


_SPECIAL = {b'\\Trash': 'deleteditems', b'\\Junk': 'junkemail', b'\\Sent': 'sentitems',
            b'\\Drafts': 'drafts', b'\\Archive': 'archive', b'\\All': 'all',
            b'\\Flagged': 'flagged', b'\\Important': 'important', b'\\Inbox': 'inbox'}
_QUOTED = rb'"(?:[^"\\]|\\.)*"'
_LIST = re.compile(rb'^\(([^)]*)\) +(' + _QUOTED + rb'|NIL) +(.+)$', re.I)


def unquote_wire(value):
    if value.startswith(b'"'):
        if not re.fullmatch(_QUOTED, value):
            raise FolderError('IMAP_LIST_INVALID', 502, '目录引用格式异常')
        return re.sub(rb'\\(.)', rb'\1', value[1:-1])
    return value


@dataclass(frozen=True)
class Mailbox:
    raw: bytes
    path: str
    delimiter: str | None
    attributes: tuple
    system_use: str | None
    readable: bool

    @property
    def display_name(self):
        return self.path.rsplit(self.delimiter, 1)[-1] if self.delimiter else self.path

    @property
    def wire_id(self):
        return base64.urlsafe_b64encode(self.raw).decode('ascii')


def imap_catalog(mail, decode_utf7):
    status, entries = mail.list()
    if status != 'OK':
        raise FolderError('IMAP_LIST_FAILED', 502, '服务器拒绝列出目录')
    result = []
    for item in entries or []:
        if item in (None, b''):  # empty result or literal continuation
            continue
        header = item[0] if isinstance(item, tuple) else item
        match = _LIST.fullmatch(header)
        if not match:
            raise FolderError('IMAP_LIST_INVALID', 502, '目录枚举响应不完整')
        flags, delimiter, name = match.groups()
        if isinstance(item, tuple):
            raw = item[1]
            if name != b'{%d}' % len(raw):
                raise FolderError('IMAP_LIST_INVALID', 502, '目录名称长度不匹配')
        else:
            raw = unquote_wire(name)
        name = raw.decode('utf-8', errors='replace')
        path = name if getattr(mail, 'utf8_enabled', False) is True else decode_utf7(name)
        attrs = flags.split()
        lower = {v.lower() for v in attrs}
        use = next((v for k, v in _SPECIAL.items() if k.lower() in lower), None)
        result.append(Mailbox(raw, path, None if delimiter.upper() == b'NIL' else
                              unquote_wire(delimiter).decode('utf-8'),
                              tuple(v.decode('ascii') for v in attrs),
                              'inbox' if raw.upper() == b'INBOX' else use,
                              not lower.intersection({b'\\noselect', b'\\nonexistent'})))
    return result


def mailbox_argument(raw):
    if any(ch in raw for ch in (b'\r', b'\n', b'\0')):
        raise FolderError('MAILBOX_NAME_INVALID', 502, '目录名包含无法引用的字符')
    return b'"' + raw.replace(b'\\', b'\\\\').replace(b'"', b'\\"') + b'"'


GRAPH_ROOT = 'https://graph.microsoft.com/v1.0/me/mailFolders'


def graph_pages(get, url, params):
    visited = set()
    while url:
        parsed = urlsplit(url)
        if parsed.scheme != 'https' or parsed.netloc != 'graph.microsoft.com' or url in visited:
            raise FolderError('GRAPH_PAGING_INVALID', 502, 'Graph 分页地址异常')
        visited.add(url)
        try:
            page = get(url, params)
        except FolderError as exc:
            if url == GRAPH_ROOT and params is not None and exc.status in (401, 403):
                raise FolderError('GRAPH_MAILBOX_ACCESS_DENIED', exc.status, 'Graph 未授权读取邮箱目录') from exc
            raise FolderError(exc.code, exc.status, f'{exc}（{parsed.path}）') from exc
        yield page
        url, params = page.get('@odata.nextLink'), None


def graph_catalog(get):
    """get(url, params) fetches one authenticated Graph resource."""
    folders = {}
    pending = [(GRAPH_ROOT, None, '')]
    while pending:
        url, parent, prefix = pending.pop()
        params = {'includeHiddenFolders': 'true', '$select': 'id,displayName,childFolderCount'}
        for page in graph_pages(get, url, params):
            for item in page['value']:
                key = item['id']
                if key in folders:
                    continue
                name = item['displayName']
                path = prefix + name
                folders[key] = dict(display_name=name, path=path, parent_id=parent,
                                    readable=True, system_use=None)
                if item['childFolderCount']:
                    pending.append((GRAPH_ROOT + '/' + quote(key, safe='') + '/childFolders', key, path + '/'))
    for role in ('inbox', 'junkemail', 'deleteditems', 'sentitems', 'drafts', 'archive',
                 'outbox', 'clutter', 'conversationhistory', 'searchfolders', 'syncissues',
                 'conflicts', 'localfailures', 'serverfailures', 'scheduled'):
        try:
            key = get(f'{GRAPH_ROOT}/{role}', {'$select': 'id'})['id']
            if key in folders:
                folders[key]['system_use'] = role
        except FolderError as exc:
            if exc.status != 404:
                raise
    return folders
