import pytest
from outlook_web.mail_folders import GRAPH_ROOT, FolderError, graph_catalog


def folder(key, children=0):
    return dict(id=key, displayName='同名目录', childFolderCount=children)


def test_nested_graph_pages_and_well_known_ids():
    root2, child = GRAPH_ROOT + '?skip=2', GRAPH_ROOT + '/p/childFolders'
    pages = {
        GRAPH_ROOT: {'value': [folder('p', 2)], '@odata.nextLink': root2},
        root2: {'value': [folder('s'), folder('p', 2)]},
        child: {'value': [folder('x', 1)], '@odata.nextLink': child+'?next=2'},
        child+'?next=2': {'value': [folder('y')]},
        GRAPH_ROOT+'/x/childFolders': {'value': [folder('z')]},
    }

    def get(url, params):
        if url == GRAPH_ROOT+'/deleteditems':
            return {'id': 's'}
        if url in pages:
            if '?' in url:
                assert params is None
            else:
                assert params['includeHiddenFolders'] == 'true'
            return pages.pop(url)
        raise FolderError('MISSING', 404, 'missing')

    result = graph_catalog(get)
    assert not pages
    assert result['s']['system_use'] == 'deleteditems'
    assert result['y']['system_use'] is None
    assert result['z']['parent_id'] == 'x'
    assert result['y']['parent_id'] == 'p'


@pytest.mark.parametrize('link', [GRAPH_ROOT, 'https://other.invalid/next'])
def test_incomplete_graph_enumeration(link):
    def get(url, params):
        if url == GRAPH_ROOT:
            return {'value': [], '@odata.nextLink': link}
        raise FolderError('MISSING', 404, 'missing')
    with pytest.raises(FolderError, match='分页'):
        graph_catalog(get)
