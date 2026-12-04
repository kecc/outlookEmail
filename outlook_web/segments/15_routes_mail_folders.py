"""Folder-scoped external read endpoints. Loaded into the application's shared namespace."""


def imap_endpoint(account, server=None):
    if account.get('account_type') == 'imap':
        return account['imap_host'].lower(), int(account.get('imap_port') or 993)
    return server or IMAP_SERVER_NEW, IMAP_PORT


def folder_ref(account, channel, mailbox, endpoint=None, readable=True):
    return mf.reference(app.secret_key, 'f1', account, channel, endpoint, mailbox, readable)


def message_ref(account, folder_id, message_id):
    return mf.reference(app.secret_key, 'm1', account, folder_id, message_id)


def folder_account(email_addr):
    if not email_addr:
        raise mf.FolderError('EMAIL_REQUIRED', 400, '缺少 email 参数')
    account = resolve_account_for_email_api(email_addr)
    if not account:
        raise mf.FolderError('ACCOUNT_NOT_FOUND', 404, '邮箱账号不存在')
    if account.get('icloud_address'):
        raise mf.FolderError('UNSUPPORTED_ACCOUNT', 403, '隔离地址不支持普通邮箱目录访问')
    return account


def graph_folder_client(account):
    proxy = get_account_proxy_url(account)
    fallbacks = get_account_proxy_failover_urls(account)
    token = get_access_token_graph_result(account['client_id'], account['refresh_token'], proxy,
                                          fallbacks, account=account)
    if not token.get('success'):
        raise mf.FolderError('GRAPH_AUTH_FAILED', 502, '无法获取 Graph 读取授权')

    def get(url, params=None):
        response = get_with_proxy_fallback(
            url, params=params, headers={'Authorization': 'Bearer ' + token['access_token']},
            timeout=HTTP_REQUEST_TIMEOUT, proxy_url=proxy, fallback_proxy_urls=fallbacks)
        if response.status_code != 200:
            raise mf.FolderError('GRAPH_READ_FAILED', response.status_code, 'Graph 无法读取请求的目录或邮件')
        return response.json()
    return get


@contextmanager
def imap_folder_session(account, endpoint):
    proxy = get_account_proxy_url(account)
    host, port = endpoint
    generic = account.get('account_type') == 'imap'
    if generic:
        if (host, port) != imap_endpoint(account):
            raise mf.FolderError('MAIL_SERVER_CHANGED', 409, '邮箱配置已变更，请重新发现目录')
    elif host not in (IMAP_SERVER_NEW, IMAP_SERVER_OLD) or port != IMAP_PORT:
        raise mf.FolderError('MAIL_SERVER_CHANGED', 409, 'IMAP 通道已变更')
    if not generic:
        token = get_access_token_imap_result(account['client_id'], account['refresh_token'], proxy,
                                             get_account_proxy_failover_urls(account), account=account)
        if not token.get('success'):
            raise mf.FolderError('IMAP_AUTH_FAILED', 502, '无法获取 IMAP 读取授权')
    mail = create_imap_connection(host, port, proxy)
    try:
        if generic:
            mail.login(account['email'], account['imap_password'])
            if host not in GMAIL_IMAP_HOSTS:
                send_imap_id(mail, account.get('provider'), host)
        else:
            auth = f"user={account['email']}\1auth=Bearer {token['access_token']}\1\1".encode()
            mail.authenticate('XOAUTH2', lambda _: auth)
        yield mail
    finally:
        try:
            mail.logout()
        except (OSError, imaplib.IMAP4.error):
            pass


def imap_discovery(account, endpoint):
    with imap_folder_session(account, endpoint) as mail:
        boxes = mf.imap_catalog(mail, decode_imap_utf7)
    ids = {box.raw: folder_ref(account, 'imap', box.wire_id, endpoint, box.readable) for box in boxes}
    inferred = {}
    for role in ('inbox', 'junkemail', 'deleteditems'):
        matches = imap_role_matches(boxes, account.get('provider'), role)
        if len(matches) == 1:
            inferred.setdefault(matches[0].raw, []).append(role)
    result = []
    for box in boxes:
        parent = None
        if box.delimiter:
            prefix, separator, _ = box.raw.rpartition(box.delimiter.encode())
            if separator:
                parent = ids.get(prefix)
        roles = inferred.get(box.raw, [])
        system_use = box.system_use or (roles[0] if len(roles) == 1 else None)
        result.append(dict(folder_id=ids[box.raw], display_name=box.display_name, path=box.path,
                           parent_id=parent, readable=box.readable, system_use=system_use,
                           delimiter=box.delimiter, attributes=list(box.attributes)))
    return result


def discover_mail_folders(account):
    if account.get('account_type') == 'imap':
        return imap_discovery(account, imap_endpoint(account))
    for channel in get_outlook_mail_channel_order(account):
        if channel == 'graph':
            try:
                folders = mf.graph_catalog(graph_folder_client(account))
            except mf.FolderError as exc:
                if exc.code not in ('GRAPH_AUTH_FAILED', 'GRAPH_MAILBOX_ACCESS_DENIED'):
                    raise
                last_error = exc
                continue
            ids = {key: folder_ref(account, 'graph', key) for key in folders}
            return [dict(item, folder_id=ids[key], parent_id=ids.get(item['parent_id']))
                    for key, item in folders.items()]
        for server in (IMAP_SERVER_NEW, IMAP_SERVER_OLD):
            try:
                return imap_discovery(account, imap_endpoint(account, server))
            except mf.FolderError as exc:
                if exc.code != 'IMAP_AUTH_FAILED':
                    raise
                last_error = exc
            except imaplib.IMAP4.error:
                last_error = mf.FolderError('IMAP_SESSION_FAILED', 502, 'IMAP 通道无法建立会话')
    raise last_error


def select_external_mailbox(mail, raw):
    status, data = mail.select(mf.mailbox_argument(raw), readonly=True)
    if status == 'OK' and data and data[0].isdigit():
        return int(data[0])
    if status == 'OK':
        raise mf.FolderError('IMAP_EXAMINE_INVALID', 502, '服务器未返回目录邮件数')
    text = str(data).lower()
    if 'noperm' in text or 'permission' in text or 'denied' in text or 'unsafe login' in text:
        raise mf.FolderError('FOLDER_ACCESS_DENIED', 403, '服务器拒绝访问该目录')
    if '[nonexistent]' in text or not any(box.raw == raw for box in mf.imap_catalog(mail, decode_imap_utf7)):
        raise mf.FolderError('FOLDER_NOT_FOUND', 404, '目录已不存在，请重新发现目录')
    raise mf.FolderError('IMAP_EXAMINE_FAILED', 502, '服务器拒绝只读打开该目录')


def scoped_imap_read(account, endpoint, mailbox, skip, top, message_id):
    raw = base64.urlsafe_b64decode(mailbox)
    with imap_folder_session(account, endpoint) as mail:
        count = select_external_mailbox(mail, raw)
        if message_id is not None:
            status, data, _, attempts = fetch_imap_message(mail, message_id, '(BODY.PEEK[])')
            if status != 'OK':
                if any(a['status'] in ('TimeoutError', 'timeout') for a in attempts):
                    raise mf.FolderError('MAIL_READ_TIMEOUT', 504, '正文读取超时')
                raise mf.FolderError('IMAP_FETCH_FAILED', 502, '正文读取失败')
            body, metadata = parse_imap_fetch_response(data)
            if body is None:
                raise mf.FolderError('IMAP_FETCH_FAILED', 502, '服务器未返回正文')
            return {'email': build_email_detail_from_message(email.message_from_bytes(body), message_id,
                                                             extract_imap_internaldate(metadata))}
        end = max(count - skip, 0)
        start = max(0, end - top)
        records = []
        if end > start:
            if not get_imap_uidvalidity(mail):
                raise mf.FolderError('IMAP_STABLE_ID_UNAVAILABLE', 502, '服务器未返回 UIDVALIDITY')
            # Sequence numbers locate this page only. Every returned identity comes from FETCH UID.
            ids = [str(i) for i in range(end, start, -1)]
            timing = new_imap_timing_context(account['email'], endpoint[0], mailbox, 'list')
            records = fetch_imap_list_items(mail, ids, 'sequence', timing,
                                            gmail=endpoint[0].lower() in GMAIL_IMAP_HOSTS)
            if len(records) != len(ids):
                raise mf.FolderError('IMAP_PAGE_CHANGED', 409, '目录在读取期间已变更，请刷新列表')
        return dict(emails=records, has_more=start > 0, method='IMAP', request_method='imap')


def scoped_graph_read(account, mailbox, folder_id, skip, top, message_id):
    get = graph_folder_client(account)
    url = mf.GRAPH_ROOT + '/' + quote(mailbox, safe='') + '/messages'
    if message_id is not None:
        detail = get(url + '/' + quote(message_id, safe=''))
        if detail.get('id') != message_id:
            raise mf.FolderError('MESSAGE_REFERENCE_EXPIRED', 409, '邮件引用已失效')
        return {'email': format_graph_email_detail(detail, [])}
    params = {'$top': max(1, top), '$skip': skip, '$orderby': 'receivedDateTime desc',
              '$select': 'id,subject,from,toRecipients,ccRecipients,internetMessageHeaders,receivedDateTime,isRead,hasAttachments,bodyPreview'}
    rows = []
    for page in mf.graph_pages(get, url, params):
        remaining = top - len(rows)
        rows.extend(format_graph_email_item(item, folder_id) for item in page['value'][:remaining])
        more = len(page['value']) > remaining or bool(page.get('@odata.nextLink'))
        if len(rows) == top:
            break
    return dict(emails=rows, has_more=more, method='Graph API', request_method='graph')



def scoped_folder_read(account, folder_id, skip=0, top=1, ref=None):
    channel, endpoint, mailbox, readable = mf.read_reference(app.secret_key, 'f1', account, folder_id)
    if not readable:
        raise mf.FolderError('FOLDER_NOT_SELECTABLE', 403, '该目录不可选择')
    message_id = None
    if ref is not None:
        bound_folder, message_id = mf.read_reference(app.secret_key, 'm1', account, ref)
        if bound_folder != folder_id:
            raise mf.FolderError('FOLDER_MISMATCH', 400, '邮件引用与目录不匹配')
    if channel == 'graph':
        if account.get('account_type') == 'imap':
            raise mf.FolderError('MAIL_SERVER_CHANGED', 409, '账号通道已变更，请重新发现目录')
        result = scoped_graph_read(account, mailbox, folder_id, skip, top, message_id)
    else:
        result = scoped_imap_read(account, endpoint, mailbox, skip, top, message_id)
    for item in result.get('emails', []):
        item.update(folder=folder_id, folder_id=folder_id, message_ref=message_ref(account, folder_id, item['id']))
    return dict(result, success=True, folder_id=folder_id)


def external_folder_response(operation):
    addr = get_query_arg_preserve_plus('email', '').strip()
    try:
        account = folder_account(addr)
        result = operation(account)
        return jsonify(add_resolved_account_metadata(result, addr, account))
    except mf.FolderError as exc:
        code, status, message = exc.code, exc.status, str(exc)
    except ImapMessageIdentityError as exc:
        result = imap_identity_error_result(exc)
        return jsonify(result), result['error']['status']
    except (TimeoutError, requests.Timeout):
        code, status, message = 'MAIL_READ_TIMEOUT', 504, '读取超时，可重试当前目录'
    except (imaplib.IMAP4.error, OSError, requests.RequestException, ValueError, KeyError):
        code, status, message = 'MAIL_READ_FAILED', 502, '邮件服务器通信失败或响应不完整'
    return jsonify(success=False, error={'code': code, 'message': message, 'status': status}), status


@app.route('/api/external/folders')
@api_key_required
def api_external_folders():
    return external_folder_response(lambda account: dict(success=True, folders=discover_mail_folders(account)))


@app.route('/api/external/emails/detail')
@api_key_required
def api_external_folder_detail():
    return external_folder_response(lambda account: scoped_folder_read(
        account, request.args.get('folder', ''), ref=request.args.get('message_ref', '')))


assert_endpoint_protection('api_external_folders', '_requires_api_key', 'api_key_required')
assert_endpoint_protection('api_external_folder_detail', '_requires_api_key', 'api_key_required')


def external_scoped_list(account, folder, skip, top, subject, sender, keyword):
    result = scoped_folder_read(account, folder, skip, top)
    if subject or sender or keyword:
        result['emails'] = [row for row in result['emails']
                            if email_matches_filters(account, row, subject, sender, keyword)]
    return result


def imap_folder_rows(account, result, folder, endpoint):
    rows = format_email_items(result.get('emails', []), folder)
    if result.get('wire_id'):
        fid = folder_ref(account, 'imap', result['wire_id'], endpoint)
        for row in rows:
            row['folder_id'] = fid
            if re.fullmatch(r'imap:[1-9]\d*:[1-9]\d*', row['id']):
                row['message_ref'] = message_ref(account, fid, row['id'])
    return rows


def graph_folder_row(account, item, folder):
    row = format_graph_email_item(item, folder)
    if item.get('parentFolderId'):
        fid = folder_ref(account, 'graph', item['parentFolderId'])
        row.update(folder_id=fid, message_ref=message_ref(account, fid, item['id']))
    return row
