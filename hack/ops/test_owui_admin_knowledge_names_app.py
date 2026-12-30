"""F11 knowledge name and description privacy on a throwaway Open WebUI 0.11.4 app with synthetic SQLite data.

    <venv>/bin/python -I hack/ops/test_owui_admin_knowledge_names_app.py [--bijlagen DIR]
"""
import asyncio
import importlib.util
import inspect
import os
import shutil
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

BIJLAGEN = Path(__file__).resolve().parents[2] / 'kubernetes/main/apps/family-ai/open-webui/app/bijlagen'
if '--bijlagen' in sys.argv:
    i = sys.argv.index('--bijlagen')
    BIJLAGEN = Path(sys.argv[i + 1])
    del sys.argv[i : i + 2]
TMP = Path(tempfile.mkdtemp(prefix='f11names-'))
VENDOR = Path(importlib.util.find_spec('open_webui').submodule_search_locations[0])
shutil.copytree(VENDOR, TMP / 'open_webui', ignore=shutil.ignore_patterns('__pycache__', 'frontend'))
for f in (BIJLAGEN / 'files').iterdir():
    if f.suffix == '.py' and f.name.startswith(('open_webui--', 'service--')):
        dest = TMP.joinpath(*f.name.split('--'))
        dest.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy(f, dest)
(TMP / 'data').mkdir()
os.environ.update(
    DATA_DIR=str(TMP / 'data'),
    DATABASE_URL=f"sqlite:///{TMP / 'data' / 'webui.db'}",
    WEBUI_SECRET_KEY='test-only-' + 'x' * 32,
    ENV='test',
    USE_SLIM_DOCKER='true',
    ENABLE_ADMIN_EXPORT='false',
    OFFLINE_MODE='true',
    RAG_EMBEDDING_ENGINE='openai',
    BYPASS_EMBEDDING_AND_RETRIEVAL='false',
    ENABLE_OLLAMA_API='false',
    ENABLE_OPENAI_API='false',
    DATABASE_ENABLE_SESSION_SHARING='true',
)
os.environ.pop('DATABASE_TYPE', None)
os.environ.pop('ENABLE_ADMIN_FILE_ACCESS', None)
os.environ.pop('BYPASS_ADMIN_ACCESS_CONTROL', None)
os.environ.pop('ENABLE_ADMIN_WORKSPACE_CONTENT_ACCESS', None)
sys.path.insert(0, str(TMP))
# Skip optional local embeddings imported by LangChain on macOS.
if sys.platform == 'darwin':
    sys.modules['transformers'] = None

from fastapi import FastAPI  # noqa: E402
from httpx import ASGITransport, AsyncClient  # noqa: E402
from open_webui.main import app  # noqa: E402
from open_webui.models.access_grants import AccessGrants  # noqa: E402
from open_webui.models.files import FileForm, Files  # noqa: E402
from open_webui.models.groups import GroupForm, Groups  # noqa: E402
from open_webui.models.knowledge import KnowledgeForm, Knowledges  # noqa: E402
from open_webui.models.users import Users  # noqa: E402
from open_webui.retrieval import utils as retrieval_utils  # noqa: E402
from open_webui.routers import groups, knowledge, retrieval, users  # noqa: E402
from open_webui.tools import builtin, knowledge_fs  # noqa: E402
from open_webui.utils.auth import create_token  # noqa: E402
from starlette.routing import Match  # noqa: E402

client = AsyncClient(transport=ASGITransport(app=app), base_url='http://testserver')
loop = asyncio.new_event_loop()
run = loop.run_until_complete
admin = run(Users.insert_new_user('admin-1', 'Admin', 'admin@example.invalid', '/user.png', 'admin'))
kid = run(Users.insert_new_user('kid-1', 'Kid', 'kid@example.invalid', '/user.png', 'user'))
READ = {'principal_type': 'user', 'principal_id': admin.id, 'permission': 'read'}
ROOT = '/api/v1/knowledge/'


def seed(owner, label, grants=()):
    form = KnowledgeForm(name=f'base-{label}', description=f'description-{label}', access_grants=list(grants))
    kb = run(Knowledges.insert_new_knowledge(owner.id, form))
    file = FileForm(id=label, filename=f'{label}.txt', path='', data={'content': 'sample text'}, meta={})
    run(Files.insert_new_file(owner.id, file))
    run(Knowledges.add_file_to_knowledge_by_id(kb.id, label, owner.id))
    return kb


private = seed(kid, 'private-7182')
shared = seed(kid, 'shared', [READ])
own = seed(admin, 'own')
bases = (private, shared, own)
attached = [{'type': 'collection', 'id': kb.id} for kb in bases]
context = {'__request__': mock.Mock(app=app), '__user__': admin.model_dump()}


def http(path, user=admin, body=None, *, client=client):
    headers = {'Authorization': 'Bearer ' + create_token(data={'id': user.id})}
    return run(client.request('GET' if body is None else 'POST', path, headers=headers, json=body))


class UserPreviewParity(unittest.TestCase):
    prefix = '/api/v1/users'
    path = prefix + '/{user_id}/preview'

    @classmethod
    def setUpClass(cls):
        spec = importlib.util.spec_from_file_location('vendor_users', VENDOR / 'routers/users.py')
        cls.vendor = importlib.util.module_from_spec(spec)
        sys.modules[spec.name] = cls.vendor
        cls.addClassCleanup(sys.modules.pop, spec.name)
        spec.loader.exec_module(cls.vendor)
        cls.reference = FastAPI()
        cls.reference.include_router(cls.vendor.router, prefix=cls.prefix)
        cls.vendor_client = AsyncClient(transport=ASGITransport(app=cls.reference), base_url='http://testserver')
        cls.addClassCleanup(lambda: run(cls.vendor_client.aclose()))

    def test_route(self):
        def preview(application):
            matches = [r for r in application.routes if r.path == self.path and 'GET' in r.methods]
            self.assertEqual(len(matches), 1, matches)
            return matches[0]

        def dependencies(node):
            return [(d.name, d.call, dependencies(d)) for d in node.dependencies]

        actual, expected = preview(app), preview(self.reference)
        scope = {'type': 'http', 'method': 'GET', 'path': self.path.format(user_id=kid.id)}
        first = next(r for r in app.routes if r.matches(scope)[0] == Match.FULL)
        self.assertIs(first, actual)
        self.assertIs(actual.endpoint, groups.get_user_preview)
        self.assertIs(expected.endpoint, self.vendor.get_user_preview)
        self.assertEqual(dependencies(actual.dependant), dependencies(expected.dependant))
        self.assertEqual(
            list(inspect.signature(actual.endpoint).parameters), list(inspect.signature(expected.endpoint).parameters)
        )
        for attr in ('dependencies', 'status_code', 'response_model', 'methods'):
            self.assertEqual(getattr(actual, attr), getattr(expected, attr), attr)

    def test_users_router(self):
        # The wrapper keeps the vendor endpoint name, so compare the entire ordered list.
        def routes(router):
            return [(r.path, r.methods, r.endpoint.__name__) for r in router.routes]

        self.assertEqual(routes(users.router), routes(self.vendor.router))

    def test_denials(self):
        pending = run(Users.insert_new_user('pending-1', 'Pending', 'pending@example.invalid', '/user.png', 'pending'))
        for role, token, target, status in (
            ('missing', None, kid.id, 401),
            ('invalid', 'bad-token', kid.id, 401),
            ('user', create_token(data={'id': kid.id}), kid.id, 401),
            ('pending', create_token(data={'id': pending.id}), kid.id, 401),
            ('admin', create_token(data={'id': admin.id}), 'unknown', 404),
        ):
            with self.subTest(role=role):
                url = self.path.format(user_id=target)
                headers = {'Authorization': f'Bearer {token}'} if token else {}
                expected = run(self.vendor_client.get(url, headers=headers))
                actual = run(client.get(url, headers=headers))
                self.assertEqual(expected.status_code, status)
                self.assertEqual(actual.status_code, expected.status_code)
                self.assertEqual(actual.content, expected.content)

    def test_admin_preview(self):
        # Two readable bases survive, so their relative order matters.
        grant = ('knowledge', own.id, 'user', kid.id, 'read')
        run(AccessGrants.grant_access(*grant))
        self.addCleanup(lambda: run(AccessGrants.revoke_access(*grant)))
        url = self.path.format(user_id=kid.id)
        vendor = http(url, client=self.vendor_client)
        self.assertEqual(vendor.status_code, 200)
        items = vendor.json()['knowledge']['items']
        self.assertCountEqual([item['id'] for item in items], [private.id, shared.id, own.id])
        for enabled in (True, False):
            with self.subTest(enabled=enabled), mock.patch.object(groups, 'ENABLE_ADMIN_FILE_ACCESS', enabled):
                expected = vendor.json()
                if not enabled:
                    expected['knowledge']['items'] = [item for item in items if item['id'] != private.id]
                actual = http(url)
                self.assertEqual(actual.status_code, vendor.status_code)
                self.assertEqual(actual.json(), expected)


class KnowledgeNames(unittest.TestCase):
    def assert_hidden(self, text):
        self.assertNotIn(private.name, text)
        self.assertNotIn(private.description, text)

    def assert_visible(self, text, *visible):
        for kb in visible:
            self.assertIn(kb.name, text)
            self.assertIn(kb.description, text)

    def test_lists_and_search(self):
        self.assertFalse(knowledge.ENABLE_ADMIN_FILE_ACCESS)
        self.assertTrue(knowledge.BYPASS_ADMIN_ACCESS_CONTROL)
        for path in ('', 'search', 'search?query=base-', 'search/files', 'search/files?query=txt'):
            with self.subTest(path=path):
                res = http(ROOT + path)
                self.assertEqual(res.status_code, 200)
                self.assert_hidden(res.text)
                self.assert_visible(res.text, own, shared)
                self.assertEqual(res.json()['total'], 2)
                self.assert_visible(http(ROOT + path, kid).text, private, shared)
        for query in (private.name, private.description):
            with self.subTest(query=query):
                res = http(ROOT + 'search?query=' + query)
                self.assertEqual(res.json(), {'items': [], 'total': 0})
                self.assert_visible(http(ROOT + 'search?query=' + query, kid).text, private)

    def test_by_id_and_export_header(self):
        for path in ('', '/files', '/files/pending', '/export'):
            with self.subTest(path=path):
                res = http(ROOT + private.id + path)
                self.assert_hidden(str(res.headers) + res.text)
                self.assertIn(res.status_code, (400, 401, 403, 404))
                for kb, label in ((own, 'own'), (shared, 'shared')):
                    res = http(ROOT + kb.id + path)
                    self.assertEqual(res.status_code, 200)
                    if not path:
                        self.assert_visible(res.text, kb)
                    elif path == '/export':
                        self.assertIn(kb.name + '.zip', res.headers['content-disposition'])
                    elif path == '/files':
                        self.assertIn(label + '.txt', res.text)
        self.assert_visible(http(ROOT + private.id, kid).text, private)

    def test_live_db_export_disabled(self):
        # The deployment separately denies raw SQLite downloads.
        self.assertEqual(http('/api/v1/utils/db/download').status_code, 401)

    def test_previews(self):
        group = run(Groups.insert_new_group(admin.id, GroupForm(name='other-group', description='test')))
        for kb in (private, shared):
            run(AccessGrants.grant_access('knowledge', kb.id, 'group', group.id, 'read'))
        for path in (f'users/{kid.id}', f'groups/id/{group.id}'):
            with self.subTest(path=path):
                url = f'/api/v1/{path}/preview'
                res = http(url)
                self.assertEqual(res.status_code, 200)
                self.assert_hidden(res.text)
                self.assertIn(shared.name, res.text)
                with mock.patch.object(groups, 'ENABLE_ADMIN_FILE_ACCESS', True, create=True):
                    self.assertIn(private.name, http(url).text)
        run(Groups.add_users_to_group(group.id, [admin.id]))
        self.addCleanup(lambda: run(Groups.remove_users_from_group(group.id, [admin.id])))
        self.assert_visible(http(ROOT + 'search').text, private)
        self.assert_visible(http(ROOT + private.id).text, private)
        self.assertIn(private.name, http(f'/api/v1/groups/id/{group.id}/preview').text)
        res = http(f'/api/v1/users/{admin.id}/preview')
        self.assertIn(own.name, res.text)
        self.assertIn(shared.name, res.text)

    def test_maintenance_responses(self):
        # Keep the real file/knowledge links and grants. Skip only indexing and vector I/O.
        self.enterContext(mock.patch.object(knowledge, 'ASYNC_VECTOR_DB_CLIENT', mock.AsyncMock()))
        self.enterContext(mock.patch.object(knowledge, 'process_file', mock.AsyncMock()))
        url = ROOT + private.id
        with mock.patch.object(knowledge, 'ENABLE_ADMIN_FILE_ACCESS', True):
            self.assert_visible(http(url + '/access/update', body={'access_grants': []}).text, private)
        for path, body in (
            ('access/update', {'access_grants': []}),
            ('file/add', {'file_id': 'own'}),
            ('files/batch/add', [{'file_id': 'own'}]),
            ('file/update', {'file_id': 'own'}),
            ('file/remove?delete_file=false', {'file_id': 'own'}),
            ('reset', {}),
        ):
            with self.subTest(path=path):
                res = http(url + '/' + path, body=body)
                self.assertEqual(res.status_code, 200, res.text)
                self.assert_hidden(res.text)
                self.assert_visible(http(url, kid).text, private)
        run(Knowledges.add_file_to_knowledge_by_id(private.id, 'private-7182', kid.id))
        self.enterContext(mock.patch.object(app.state, 'EMBEDDING_FUNCTION', mock.AsyncMock(), create=True))
        res = http(url + '/update', body={'name': private.name, 'description': private.description})
        self.assertEqual(res.status_code, 200)
        self.assert_hidden(res.text)
        self.assert_visible(http(url, kid).text, private)

    def test_raw_metadata_collection(self):
        # The system index stores the name and description together in each document.
        hit = {'documents': [[private.name + '\n\n' + private.description]]}
        self.enterContext(mock.patch.object(app.state, 'EMBEDDING_FUNCTION', mock.AsyncMock(), create=True))
        self.enterContext(mock.patch.object(retrieval, 'query_doc', return_value=hit))
        self.enterContext(mock.patch.object(retrieval, 'query_collection', return_value=hit))
        index = knowledge.KNOWLEDGE_BASES_COLLECTION
        for path, fields in (('doc', {'collection_name': index}), ('collection', {'collection_names': [index]})):
            with self.subTest(path=path):
                body = dict(fields, query='sample', hybrid=False)
                res = http('/api/v1/retrieval/query/' + path, body=body)
                self.assert_hidden(res.text)
                self.assertEqual(res.status_code, 403)
                with mock.patch.object(retrieval_utils, 'ENABLE_ADMIN_FILE_ACCESS', True):
                    self.assert_visible(http('/api/v1/retrieval/query/' + path, body=body).text, private)

    def test_builtin(self):
        for call, args, kwargs in (
            (builtin.list_knowledge_bases, (), {}),
            (builtin.search_knowledge_bases, ('base-',), {}),
            (builtin.list_knowledge, (), {'__model_knowledge__': attached}),
            (builtin.search_knowledge_files, ('txt',), {}),
            (builtin.search_knowledge_files, ('txt',), {'__model_knowledge__': attached}),
            (builtin.grep_knowledge_files, ('sample',), {'__model_knowledge__': attached}),
        ):
            with self.subTest(tool=call.__name__, attached=bool(kwargs)):
                text = run(call(*args, **kwargs, **context))
                self.assert_hidden(text)
                self.assertNotIn('private-7182.txt', text)
                if call == builtin.grep_knowledge_files:
                    self.assertIn('own.txt', text)
                    self.assertIn('shared.txt', text)
                elif call == builtin.search_knowledge_files:
                    self.assertIn(own.name, text)
                    self.assertIn(shared.name, text)
                else:
                    self.assert_visible(text, own, shared)
        for label, kb in zip(('private-7182', 'shared', 'own'), bases):
            with self.subTest(label=label):
                view = run(builtin.view_knowledge_file(label, **context))
                search = run(builtin.search_knowledge_files('txt', knowledge_id=kb.id, **context))
                self.assert_hidden(view + search)
                if kb == private:
                    self.assertIn('Access denied', view)
                    self.assertIn('Access denied', search)
                else:
                    self.assertIn(kb.name, view)
                    self.assertIn(label + '.txt', search)

    def test_semantic_tools(self):
        # A deterministic vector backend. The tool must restrict the candidate IDs itself.
        embedding = mock.AsyncMock(return_value=[1.0])
        self.enterContext(mock.patch.object(app.state, 'EMBEDDING_FUNCTION', embedding, create=True))

        async def search(*, filter, **kwargs):
            ids = filter['knowledge_base_id']['$in']
            return mock.Mock(ids=[ids], distances=[[1.0] * len(ids)])

        self.enterContext(mock.patch.object(knowledge.ASYNC_VECTOR_DB_CLIENT, 'search', search))
        result = run(builtin.query_knowledge_bases('sample', **context))
        self.assert_hidden(result)
        self.assert_visible(result, own, shared)

        async def chunks(request, *, collection_names, **kwargs):
            names = [kb.name for kb in bases if kb.id in collection_names]
            return {'documents': [names], 'metadatas': [[{} for name in names]]}

        self.enterContext(mock.patch.object(retrieval_utils, 'query_collection', chunks))
        for kwargs in ({}, {'knowledge_ids': [kb.id for kb in bases]}, {'__model_knowledge__': attached}):
            with self.subTest(scope=list(kwargs)):
                result = run(builtin.query_knowledge_files('sample', **kwargs, **context))
                self.assert_hidden(result)
                self.assertIn(shared.name, result)
                self.assertIn(own.name, result)

    def test_knowledge_fs(self):
        user = admin.model_dump()
        for scope in (None, attached):
            with self.subTest(attached=bool(scope)):
                self.assertEqual(run(knowledge_fs._get_accessible_kb_ids(user, scope, private.id)), [])
                ids = run(knowledge_fs._get_accessible_kb_ids(user, scope))
                self.assert_hidden(str(ids))
                self.assert_visible(str(ids), own, shared)
                files = run(knowledge_fs._get_accessible_files(user, scope))
                self.assert_hidden(str(files))
                self.assertIn(shared.name, str(files))
                self.assertIn(own.name, str(files))
                self.assertIsNone(run(knowledge_fs._resolve_file('private-7182.txt', user, scope)))
                for command in ('ls', 'ls -a', 'tree', 'find "*.txt"', 'stat private-7182.txt', 'stat shared.txt'):
                    with self.subTest(command=command):
                        result = run(knowledge_fs.kb_exec(command, __model_knowledge__=scope, **context))
                        self.assert_hidden(result)
                        if command == 'stat private-7182.txt':
                            self.assertIn('File not found', result)
                        else:
                            self.assertIn(shared.name, result)
                            if command != 'stat shared.txt':
                                self.assertIn(own.name, result)

    def test_ambiguous_filename(self):
        # Even content-only commands can name bases when several files match.
        for kb in bases:
            file = FileForm(id='dup-' + kb.id, filename='same.txt', path='', data={'content': 'sample'}, meta={})
            run(Files.insert_new_file(kb.user_id, file))
            run(Knowledges.add_file_to_knowledge_by_id(kb.id, file.id, kb.user_id))
            self.addCleanup(lambda kb=kb, fid=file.id: run(Knowledges.remove_file_from_knowledge_by_id(kb.id, fid)))
        for command in ('cat', 'head', 'tail', 'grep sample', 'wc', 'stat', 'sed -n 1,2p'):
            with self.subTest(command=command):
                result = run(knowledge_fs.kb_exec(command + ' same.txt', __model_knowledge__=attached, **context))
                self.assert_hidden(result)
                self.assertIn(own.name, result)
                self.assertIn(shared.name, result)

    def test_switch_on(self):
        for module in (knowledge, builtin, knowledge_fs, retrieval_utils):
            self.enterContext(mock.patch.object(module, 'ENABLE_ADMIN_FILE_ACCESS', True))
        for path in ('', 'search', 'search?query=7182', private.id):
            self.assert_visible(http(ROOT + path).text, private)
        self.assertIn(private.name, http(ROOT + private.id + '/export').headers['content-disposition'])
        self.assert_visible(run(builtin.list_knowledge(__model_knowledge__=attached, **context)), private)
        self.assert_visible(run(knowledge_fs.kb_exec('ls', __model_knowledge__=attached, **context)), private)
        with mock.patch.object(knowledge, 'BYPASS_ADMIN_ACCESS_CONTROL', False):
            self.assert_hidden(http(ROOT).text)
            self.assert_visible(http(ROOT + private.id).text, private)


if __name__ == '__main__':
    try:
        unittest.main()
    finally:
        run(client.aclose())
        while pending := asyncio.all_tasks(loop):
            run(asyncio.wait(pending))
        loop.close()
        shutil.rmtree(TMP, ignore_errors=True)
