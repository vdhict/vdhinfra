"""F11 note privacy on a throwaway Open WebUI 0.11.4 app with synthetic SQLite data.

    <venv>/bin/python -I hack/ops/test_owui_admin_note_access_app.py [--bijlagen DIR]
"""
import asyncio
import importlib.util
import json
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
TMP = Path(tempfile.mkdtemp(prefix='f11notes-'))
VENDOR = Path(importlib.util.find_spec('open_webui').submodule_search_locations[0])
shutil.copytree(VENDOR, TMP / 'open_webui', ignore=shutil.ignore_patterns('__pycache__', 'frontend'))
for f in (BIJLAGEN / 'files').iterdir():
    if f.suffix == '.py' and f.name.startswith('open_webui--'):
        dest = TMP.joinpath(*f.name.split('--'))
        dest.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy(f, dest)
    elif f.suffix == '.py' and f.name.startswith('service--'):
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
    OFFLINE_MODE='true',
    RAG_EMBEDDING_ENGINE='openai',
    BYPASS_EMBEDDING_AND_RETRIEVAL='false',
    ENABLE_OLLAMA_API='false',
    ENABLE_OPENAI_API='false',
    DATABASE_ENABLE_SESSION_SHARING='true',
)
os.environ.pop('DATABASE_TYPE', None)
os.environ.pop('ENABLE_ADMIN_FILE_ACCESS', None)
sys.path.insert(0, str(TMP))
# Skip optional local embeddings imported by LangChain on macOS.
if sys.platform == 'darwin':
    sys.modules['transformers'] = None

from httpx import ASGITransport, AsyncClient  # noqa: E402
from open_webui.main import app  # noqa: E402
from open_webui.models.chats import Chats  # noqa: E402
from open_webui.models.notes import NoteForm, Notes  # noqa: E402
from open_webui.models.users import Users  # noqa: E402
from open_webui.routers import notes as router  # noqa: E402
from open_webui.socket import main as socket  # noqa: E402
from open_webui.tools import builtin  # noqa: E402
from open_webui.utils.auth import create_token  # noqa: E402

# Keep HTTP and direct calls on one loop so background DB writes survive request teardown.
client = AsyncClient(transport=ASGITransport(app=app), base_url='http://testserver')
loop = asyncio.new_event_loop()
run = loop.run_until_complete
admin = run(Users.insert_new_user('admin-1', 'Admin', 'admin@example.invalid', '/user.png', 'admin'))
other = run(Users.insert_new_user('kid-1', 'Kid', 'kid@example.invalid', '/user.png', 'user'))
token = create_token(data={'id': admin.id})
SECRET = 'synthetic-private-content'
READ = {'principal_type': 'user', 'principal_id': admin.id, 'permission': 'read'}
WRITE = {**READ, 'permission': 'write'}


def http(method, path, **kw):
    headers = {'Authorization': 'Bearer ' + token}
    return run(client.request(method, '/api/v1/notes/' + path, headers=headers, **kw))


class NoteAccess(unittest.TestCase):
    def setUp(self):
        self.enterContext(mock.patch.object(router, 'BYPASS_ADMIN_ACCESS_CONTROL', True))
        self.title = 'private-title-' + self._testMethodName

    def note(self, owner=other, grants=()):
        form = NoteForm(title=self.title, data={'content': {'md': SECRET}}, access_grants=list(grants))
        return run(Notes.insert_new_note(owner.id, form))

    def assert_private(self, text):
        self.assertNotIn(self.title, text)
        self.assertNotIn(SECRET, text)

    def test_private_routes(self):
        note = self.note()
        search = http('GET', 'search')
        self.assertEqual(search.status_code, 200)
        self.assertNotIn(note.id, search.text)
        self.assert_private(search.text)
        for method, suffix, body in (
            ('GET', '', None),
            ('GET', '/chat', None),
            ('POST', '/chat', None),
            ('GET', '/chats', None),
            ('POST', '/update', {'title': 'changed', 'data': {'content': {'md': 'changed'}}}),
            ('POST', '/access/update', {'access_grants': [WRITE]}),
            ('POST', '/pin', None),
            ('DELETE', '/delete', None),
        ):
            with self.subTest(method=method, suffix=suffix):
                response = http(method, note.id + suffix, json=body)
                self.assert_private(response.text)
                self.assertEqual(response.status_code, 403, response.text)
        self.assertEqual(run(Notes.get_note_by_id(note.id)), note)
        self.assertNotIn(note.id, run(Notes.get_pinned_note_ids(admin.id)))
        self.assertIsNone(run(Chats.get_internal_chat_by_note_id(note.id, admin.id)))

    def check_socket(self, note, read, write):
        user = admin.model_dump()
        doc = 'note:' + note.id
        sio = mock.Mock(get_environ=mock.Mock(return_value={}), enter_room=mock.AsyncMock(), emit=mock.AsyncMock())
        with (
            mock.patch.object(socket, 'sio', sio),
            mock.patch.object(socket, 'get_verified_user_by_token', return_value=admin),
            mock.patch.object(socket, 'get_socket_session_user', return_value=user),
            # Simulate existing room membership so update must check write access independently.
            mock.patch.object(socket, 'get_session_ids_from_room', return_value=['sid']),
            mock.patch.object(socket, 'YDOC_MANAGER', new_callable=mock.AsyncMock) as manager,
        ):
            manager.get_updates.return_value = []
            run(socket.join_note('sid', {'note_id': note.id, 'auth': {'token': token}}))
            self.assertEqual(sio.enter_room.await_count, int(read))
            sio.enter_room.reset_mock()
            run(socket.ydoc_document_join('sid', {'document_id': doc}))
            self.assertEqual(sio.enter_room.await_count, int(read))
            self.assertEqual(manager.add_user.await_count, int(read))
            if not read:
                sio.emit.assert_not_awaited()
                manager.get_updates.assert_not_awaited()
            sio.emit.reset_mock()
            run(socket.yjs_document_update('sid', {'document_id': doc, 'update': [0, 0]}))
            self.assertEqual(manager.append_to_updates.await_count, int(write))
            self.assertEqual(sio.emit.await_count, int(write))
            run(socket.document_save_handler(doc, {'content': {'md': 'socket edit'}}, user))
        saved = run(Notes.get_note_by_id(note.id))
        if write:
            self.assertEqual(saved.data['content']['md'], 'socket edit')
        else:
            self.assertEqual(saved, note)

    def check_tool(self, note, write):
        result = run(builtin.replace_note_content(
            note.id, content='tool edit', __request__=mock.Mock(app=app), __user__=admin.model_dump()
        ))
        saved = run(Notes.get_note_by_id(note.id))
        if write:
            self.assertEqual(json.loads(result)['status'], 'success', result)
            self.assertEqual(saved.data['content']['md'], 'tool edit')
        else:
            self.assert_private(result)
            self.assertEqual(json.loads(result)['code'], 'write_access_denied')
            self.assertEqual(saved, note)

    def test_private_socket(self):
        self.check_socket(self.note(), read=False, write=False)

    def test_private_tool(self):
        self.check_tool(self.note(), write=False)

    def test_read_grant(self):
        note = self.note(grants=[READ])
        response = http('GET', note.id)
        self.assertEqual(response.status_code, 200)
        self.assertFalse(response.json()['write_access'])
        self.assertEqual(http('POST', note.id + '/update', json={'title': 'changed'}).status_code, 403)
        self.check_socket(note, read=True, write=False)
        self.check_tool(note, write=False)

    def check_full_access(self, note):
        self.assertIn(note.id, http('GET', 'search').text)
        response = http('GET', note.id)
        self.assertEqual(response.status_code, 200)
        self.assertTrue(response.json()['write_access'])
        self.check_socket(note, read=True, write=True)
        self.check_tool(note, write=True)
        for method, suffix, body in (
            ('GET', '/chat', None),
            ('POST', '/chat', None),
            ('GET', '/chats', None),
            ('POST', '/pin', None),
            ('POST', '/update', {'title': 'changed'}),
            ('POST', '/access/update', {'access_grants': [READ, WRITE]}),
            ('DELETE', '/delete', None),
        ):
            with self.subTest(method=method, suffix=suffix):
                response = http(method, note.id + suffix, json=body)
                self.assertEqual(response.status_code, 200, response.text)

    def test_owner(self):
        self.check_full_access(self.note(owner=admin))

    def test_grants(self):
        self.check_full_access(self.note(grants=[READ, WRITE]))

    def test_switch_on(self):
        for module in (router, socket, builtin):
            self.enterContext(mock.patch.object(module, 'ENABLE_ADMIN_FILE_ACCESS', True))
        note = self.note()
        with mock.patch.object(router, 'BYPASS_ADMIN_ACCESS_CONTROL', False):
            response = http('GET', 'search')
            self.assertEqual(response.status_code, 200)
            self.assertNotIn(note.id, response.text)
        self.check_full_access(note)


if __name__ == '__main__':
    try:
        unittest.main()
    finally:
        run(client.aclose())
        # Let event handlers finish their SQLite work before removing the database.
        while pending := asyncio.all_tasks(loop):
            run(asyncio.wait(pending))
        loop.close()
        shutil.rmtree(TMP, ignore_errors=True)
