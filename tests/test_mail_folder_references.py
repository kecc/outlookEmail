import pytest
from outlook_web.mail_folders import FolderError, read_reference, reference


def test_reference_roundtrip_and_scope():
    account = {'id': 1, 'email': 'a@example.org'}
    token = reference('test-key', 'f1', account, 'graph', 'a/B+中文')
    assert read_reference('test-key', 'f1', account, token) == ['graph', 'a/B+中文']
    for actor, kind, value in [(dict(account, id=2), 'f1', token),
                               (account, 'm1', token), (account, 'f1', token[:-5])]:
        with pytest.raises(FolderError):
            read_reference('test-key', kind, actor, value)
