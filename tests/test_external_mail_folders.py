"""External API contract against stateful IMAP and paged Graph transports."""
import os
import tempfile
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

os.environ.setdefault('SECRET_KEY', 'test-only-folder-key')
os.environ.setdefault('DATABASE_PATH', os.path.join(tempfile.mkdtemp(), 'folders.db'))
import web_outlook_app as api
from outlook_web import mail_folders as mf


INVOICE = b'&U9F5aA-/A "q" \\'
TRASH = b'[Gmail]/Papelera'
GMID = '18446744073709551615'


class IMAP:
    capabilities = (b'X-GM-EXT-1',)

    def __init__(self):
        self.boxes = {b'INBOX': [7], INVOICE: [7, 8], TRASH: [12], b'Trash': []}
        self.flags = {(name, uid): False for name, uids in self.boxes.items() for uid in uids}
        self.selected = None
        self.generation = 42
        self.untagged_responses = {}
        self.commands = []
        self.reject = None

    def login(self, *_):
        self.commands.append('login')

    def authenticate(self, method, callback):
        assert method == 'XOAUTH2' and b'Bearer' in callback(None)
        self.commands.append('oauth')

    def logout(self):
        self.commands.append('logout')

    def xatom(self, *args):
        self.commands.append(args[0])
        return 'OK', []

    def list(self):
        self.commands.append('LIST')
        entries = [b'(\\Noselect) "/" "&U9F5aA-"']
        for name in self.boxes:
            prefix = b'(\\Trash)' if name == TRASH else b'()'
            entries.append(prefix + b' "/" ' + mf.mailbox_argument(name))
        return 'OK', entries

    def select(self, wire, readonly=True):
        raw = mf.unquote_wire(wire.encode() if isinstance(wire, str) else wire)
        self.commands.append(('select', raw, readonly))
        if raw == self.reject:
            return 'NO', [b'[NOPERM] denied']
        if raw not in self.boxes:
            return 'NO', [b'missing']
        self.selected = raw
        self.untagged_responses['UIDVALIDITY'] = [str(self.generation).encode()]
        return 'OK', [str(len(self.boxes[raw])).encode()]

    def uid(self, command, value, query):
        if command == 'SEARCH':
            return 'OK', [b' '.join(str(i).encode() for i in self.boxes[self.selected])]
        assert command == 'FETCH'
        return self.fetch(value, query, by_uid=True)

    def search(self, *args):
        return 'OK', [b' '.join(str(i+1).encode() for i in range(len(self.boxes[self.selected])))]

    def fetch(self, value, query, by_uid=False):
        ids = value.decode() if isinstance(value, bytes) else value
        self.commands.append(('fetch', self.selected, query))
        response = []
        for seq, uid in enumerate(self.boxes[self.selected], 1):
            if str(uid if by_uid else seq) not in ids.split(','):
                continue
            if 'PEEK' not in query:
                self.flags[self.selected, uid] = True
            payload = b'Subject: shared\r\nMessage-ID: <shared@example.org>\r\n\r\n'
            field = 'BODY[HEADER]'
            if 'HEADER' not in query:
                field = 'BODY[]'
                payload += self.selected + str(uid).encode()
            gm = 'X-GM-MSGID '+GMID if 'X-GM-MSGID' in query and uid != 8 else ''
            meta = f'{seq} (UID {uid} {gm} FLAGS () {field} {{{len(payload)}}}'.encode()
            response.extend([(meta, payload), b')'])
        return 'OK', response or [None]


@pytest.fixture
def gateway(monkeypatch):
    account = dict(id=1, email='reader@gmail.com', account_type='imap', provider='gmail',
                   imap_host='imap.gmail.com', imap_port=993, imap_password='test', client_id='c', refresh_token='r')
    mail = IMAP()
    monkeypatch.setattr(api, 'resolve_account_by_address', lambda addr: account.copy() if addr == account['email'] else None)
    monkeypatch.setattr(api, 'get_external_api_key', lambda: 'fixture')
    monkeypatch.setattr(api, 'get_account_proxy_url', lambda _: '')
    monkeypatch.setattr(api, 'get_account_proxy_failover_urls', lambda _: [])
    monkeypatch.setattr(api, 'create_imap_connection', lambda *_: mail)
    monkeypatch.setattr(api, 'get_access_token_imap_result', lambda *a, **kw: dict(success=True, access_token='t'))
    monkeypatch.setattr(api, 'record_outlook_mail_channel', lambda *_: None)
    client = api.app.test_client()

    def get(path, key=True, **query):
        addr = query.pop('email', account['email'].replace('@', '+test@'))
        response = client.get('/api/external/'+path, query_string=dict(email=addr, **query),
                              headers={'X-API-Key': 'fixture'} if key else {})
        return response.status_code, response.get_json()
    return get, account, mail


@pytest.mark.parametrize('provider', ['gmail', '163', 'outlook'])
def test_folder_roundtrip(gateway, monkeypatch, provider):
    get, account, mail = gateway
    account.update(provider=provider, imap_host='imap.'+provider+'.com')
    if provider == 'outlook':
        account.update(account_type='outlook', authorization_type='imap')
        monkeypatch.setattr(api, 'get_outlook_mail_channel_order', lambda _: ('imap','graph'))
    assert get('folders', key=False)[0] == 401
    status, catalog = get('folders')
    assert status == 200 and catalog['resolved_email'] == account['email']
    assert 'LIST' in mail.commands and not any(isinstance(cmd, tuple) for cmd in mail.commands)
    folders = {row['display_name']: row for row in catalog['folders']}
    row = folders['A "q" \\']
    parent = next(item for item in folders.values() if item['folder_id'] == row['parent_id'])
    assert parent['display_name'] == '发票' and not parent['readable']
    assert get('emails', folder=parent['folder_id'])[0] == 403
    fid = row['folder_id']
    assert get('emails', folder=fid, top=0)[1]['emails'] == []
    page = get('emails', folder=fid, top=2)[1]
    assert len(page['emails']) == 2
    assert all(c[1] == INVOICE for c in mail.commands if isinstance(c, tuple))
    entry = next(msg for msg in page['emails'] if msg['id'] == 'imap:42:7')
    ref = entry['message_ref']
    status, result = get('emails/detail', folder=fid, message_ref=ref)
    assert status == 200 and result['email']['body'].strip().endswith('7')
    assert result['folder_id'] == fid
    inbox_fid = folders['INBOX']['folder_id']
    inbox_row = get('emails', folder=inbox_fid)[1]['emails'][0]
    assert inbox_row['id'] == entry['id']
    inbox_body = get('emails/detail', folder=inbox_fid, message_ref=inbox_row['message_ref'])[1]['email']['body']
    assert inbox_body.strip() == 'INBOX7' and inbox_body != result['email']['body']
    assert get('emails/detail', folder=folders['INBOX']['folder_id'], message_ref=ref)[0] == 400
    assert get('emails', folder=fid, keyword='no-such-content')[1]['emails'] == []
    if provider == 'gmail':
        assert entry['gmail_msgid'] == GMID
        assert next(item for item in page['emails'] if item['id'].endswith(':8'))['gmail_msgid'] is None
        trash = get('emails', folder='deleteditems')[1]['emails'][0]
        assert trash['gmail_msgid'] == GMID and trash['id'] != entry['id']
        assert get('emails/detail', folder=trash['folder_id'], message_ref=trash['message_ref'])[0] == 200
        mail.capabilities = ()
        assert get('emails', folder=fid)[1]['emails'][0]['gmail_msgid'] is None
    else:
        assert all('X-GM-MSGID' not in c[-1] for c in mail.commands if isinstance(c, tuple) and c[0]=='fetch')
    if provider == '163':
        assert 'ID' in mail.commands
    if provider == 'outlook':
        assert 'oauth' in mail.commands
    assert not any(mail.flags.values())
    mail.reject = INVOICE
    assert get('emails', folder=fid)[0] == 403
    assert get('emails', folder=folders['INBOX']['folder_id'])[0] == 200
    assert all(c[-1] for c in mail.commands if isinstance(c, tuple) and c[0]=='select')
    mail.reject = None
    mail.generation += 1
    assert get('emails/detail', folder=fid, message_ref=ref)[0] == 409
    del mail.boxes[INVOICE]
    assert get('emails', folder=fid)[0] == 404


def test_independent_pagination(gateway):
    get, _, mail = gateway
    fid = next(row['folder_id'] for row in get('folders')[1]['folders'] if row['parent_id'])
    first = get('emails', folder=fid)[1]
    mail.boxes[b'INBOX'].append(9)
    second = get('emails', folder=fid, skip=1)[1]
    assert first['emails'][0]['id'] == 'imap:42:8' and first['has_more']
    assert second['emails'][0]['id'] == 'imap:42:7' and not second['has_more']
    mail.boxes[INVOICE].append(9)
    assert get('emails', folder=fid, skip=1)[1]['emails'][0]['id'] == 'imap:42:8'


def test_graph_http_roundtrip(gateway, monkeypatch):
    get, account, _ = gateway
    account.update(account_type='outlook', provider='outlook')
    monkeypatch.setattr(api, 'get_outlook_mail_channel_order', lambda _: ('graph', 'imap'))
    monkeypatch.setattr(api, 'get_access_token_graph_result', lambda *a, **kw: dict(success=True, access_token='t'))
    present = True
    def graph(url, **kwargs):
        assert kwargs['headers']['Authorization'] == 'Bearer t'
        tail = url.removeprefix(mf.GRAPH_ROOT)
        status, data = 200, {}
        if not tail:
            data = {'value': [dict(id='Aa/B', displayName='项目', childFolderCount=0)]}
        elif tail == '/Aa%2FB/messages':
            data = {'value': [dict(id='Mi/x', subject='test')]}
        elif tail == '/Aa%2FB/messages/Mi%2Fx' and present:
            data = dict(id='Mi/x', body=dict(content='right body', contentType='text'))
        else:
            status = 404
        return SimpleNamespace(status_code=status, json=lambda: data)
    monkeypatch.setattr(api, 'get_with_proxy_fallback', graph)
    fid = get('folders')[1]['folders'][0]['folder_id']
    entry = get('emails', folder=fid)[1]['emails'][0]
    assert get('emails/detail', folder=fid, message_ref=entry['message_ref'])[1]['email']['body'] == 'right body'
    present = False
    assert get('emails/detail', folder=fid, message_ref=entry['message_ref'])[0] == 404


def test_list_literals_and_flat_namespace():
    mail = Mock(utf8_enabled=True)
    name = '案例&-'.encode()
    mail.list.return_value = ('OK', [(b'() NIL {%d}' % len(name), name), b'', b'() "." raw.atom'])
    literal, atom = mf.imap_catalog(mail, api.decode_imap_utf7)
    assert literal.path == '案例&-' and literal.delimiter is None
    assert atom.display_name == 'atom' and atom.raw == b'raw.atom'


@pytest.mark.parametrize(('provider', 'wire_name'), [
    ('qq', b'&XfJT0ZABkK5O9g-'), ('126', b'Deleted Messages'), ('yahoo', b'Trash'),
    ('aliyun', b'Deleted Items'), ('custom', b'Trash')])
def test_no_special_use_preserves_provider_candidates(gateway, provider, wire_name):
    get, account, mail = gateway
    account.update(provider=provider, imap_host='imap.example.org')
    mail.boxes = {wire_name: [7]}
    row, = [b for b in get('folders')[1]['folders'] if b['readable']]
    assert row['system_use'] == 'deleteditems'
    result = get('emails', folder='deleteditems')[1]['emails'][0]
    assert result['folder_id'] == row['folder_id']
    assert get('emails/detail', folder=result['folder_id'], message_ref=result['message_ref'])[0] == 200


def test_authoritative_trash_failure_never_opens_decoy(gateway):
    get, _, mail = gateway
    mail.reject = TRASH
    assert not get('emails', folder='deleteditems')[1]['success']
    assert [c[1] for c in mail.commands if isinstance(c, tuple) and c[0]=='select'] == [TRASH]


def test_invalid_bindings_and_isolated_address(gateway):
    get, account, _ = gateway
    fid = get('folders')[1]['folders'][1]['folder_id']
    assert get('emails/detail', folder=fid)[0] == 400
    account.update(id=2)
    assert get('emails', folder=fid)[0] == 400
    account.update(icloud_address='alias@example.org')
    assert get('folders')[0] == get('emails', folder=fid)[0] == 403


def test_read_timeout_and_missing_uidvalidity(gateway, monkeypatch):
    get, _, mail = gateway
    fid = get('folders')[1]['folders'][1]['folder_id']
    mail.generation = 0
    assert get('emails', folder=fid)[0] == 502
    monkeypatch.setattr(mail, 'select', Mock(side_effect=TimeoutError()))
    assert get('emails', folder=fid)[0] == 504


def test_rejected_gmail_extension_reads_ordinary_header(gateway, monkeypatch):
    get, _, mail = gateway
    fid = get('folders')[1]['folders'][1]['folder_id']
    fetch = mail.fetch
    def extension_rejected(value, query):
        if 'X-GM-MSGID' in query:
            return 'BAD', [b'unsupported']
        return fetch(value, query)
    monkeypatch.setattr(mail, 'fetch', extension_rejected)
    status, page = get('emails', folder=fid)
    assert status == 200 and page['emails'][0]['gmail_msgid'] is None


def test_discovery_failure_and_permission_loss(gateway, monkeypatch):
    get, _, mail = gateway
    fid = get('folders')[1]['folders'][1]['folder_id']
    monkeypatch.setattr(mail, 'list', lambda: ('NO', [b'unauthorized']))
    assert get('folders')[0] == 502
    mail.reject = b'INBOX'
    assert get('emails', folder=fid)[0] == 403


def test_legacy_alias_without_uidvalidity_still_lists_metadata(gateway):
    get, _, mail = gateway
    mail.generation = 0
    for alias in ('inbox', 'deleteditems'):
        status, result = get('emails', folder=alias)
        assert status == 200 and result['success']
        row, = result['emails']
        assert row['subject'] == 'shared' and row['id'].isdigit()
        assert 'message_ref' not in row
        status, error = get('emails', folder=row['folder_id'])
        assert status == 502 and error['error']['code'] == 'IMAP_STABLE_ID_UNAVAILABLE'


def test_alias_keyword_uses_listed_outlook_imap_endpoint(gateway, monkeypatch):
    get, account, mail = gateway
    account.update(account_type='outlook', provider='outlook')
    monkeypatch.setattr(api, 'get_outlook_mail_channel_order', lambda _: ('imap', 'graph'))

    def list_mail(*args, **kwargs):
        if args[6] == api.IMAP_SERVER_NEW:
            return {'success': False}
        assert args[6] == api.IMAP_SERVER_OLD
        return dict(success=True, wire_id='SU5CT1g=', emails=[{'id': 'imap:42:7', 'id_mode': 'uid'}])

    monkeypatch.setattr(api, 'get_emails_imap_with_server', list_mail)
    connect = Mock(return_value=mail)
    monkeypatch.setattr(api, 'create_imap_connection', connect)
    monkeypatch.setattr(api, 'get_email_detail_imap', Mock(side_effect=AssertionError('unbound lookup')))
    status, page = get('emails', folder='inbox', keyword='INBOX7')
    assert status == 200 and [row['id'] for row in page['emails']] == ['imap:42:7']
    connect.assert_called_once_with(api.IMAP_SERVER_OLD, api.IMAP_PORT, '')

    mail.generation += 1
    status, stale = get('emails', folder='inbox', keyword='INBOX7')
    assert status == 200 and stale['emails'] == []


@pytest.mark.parametrize('status', [401, 403])
def test_initial_graph_mailbox_denial_tries_oauth_imap(gateway, monkeypatch, status):
    get, account, mail = gateway
    account.update(account_type='outlook', provider='outlook')
    monkeypatch.setattr(api, 'get_outlook_mail_channel_order', lambda _: ('graph', 'imap'))
    monkeypatch.setattr(api, 'get_access_token_graph_result', lambda *a, **kw: dict(success=True, access_token='t'))
    denied = Mock(return_value=SimpleNamespace(status_code=status))
    monkeypatch.setattr(api, 'get_with_proxy_fallback', denied)
    http, result = get('folders')
    assert http == 200 and result['folders']
    assert denied.call_count == 1 and denied.call_args.args == (mf.GRAPH_ROOT,)
    assert 'oauth' in mail.commands and 'LIST' in mail.commands


@pytest.mark.parametrize('failure', ['next_page', 'child', 'role', 'throttled'])
def test_graph_discovery_errors_stay_with_the_selected_channel(gateway, monkeypatch, failure):
    get, account, mail = gateway
    account.update(account_type='outlook', provider='outlook')
    monkeypatch.setattr(api, 'get_outlook_mail_channel_order', lambda _: ('graph', 'imap'))
    monkeypatch.setattr(api, 'get_access_token_graph_result', lambda *a, **kw: dict(success=True, access_token='t'))

    def graph(url, **kwargs):
        if failure == 'throttled':
            return SimpleNamespace(status_code=429)
        if url == mf.GRAPH_ROOT:
            page = {'value': [dict(id='x', displayName='x', childFolderCount=int(failure == 'child'))]}
            if failure == 'next_page':
                page['@odata.nextLink'] = mf.GRAPH_ROOT + '?next=2'
            return SimpleNamespace(status_code=200, json=lambda: page)
        return SimpleNamespace(status_code=403)

    monkeypatch.setattr(api, 'get_with_proxy_fallback', graph)
    http, result = get('folders')
    assert http == (429 if failure == 'throttled' else 403)
    assert not result['success'] and 'oauth' not in mail.commands
