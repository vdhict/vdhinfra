"""F11 rest (tsk-2026-11-28-202): the remaining ways in for role admin, on a throwaway real Open WebUI app.

Run with the Python of an Open WebUI 0.11.4 install:
    <venv>/bin/python -I hack/ops/test_owui_admin_file_access_app.py [--bijlagen DIR]
Real app, real SQLite, real HTTP routes and tool functions; only synthetic users, files and text.
"""
import asyncio
import importlib.util
import json
import os
import re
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
TMP = Path(tempfile.mkdtemp(prefix='f11app-'))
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
    WEBUI_SECRET_KEY='test-only-' + 'x' * 32,
    ENV='test',
    OFFLINE_MODE='true',
    RAG_EMBEDDING_ENGINE='openai',
    BYPASS_EMBEDDING_AND_RETRIEVAL='false',
    ENABLE_OLLAMA_API='false',
    ENABLE_OPENAI_API='false',
    # without it POST /models/sync locks itself on SQLite and writes nothing (still answering 200)
    DATABASE_ENABLE_SESSION_SHARING='true',
)
os.environ.pop('ENABLE_ADMIN_FILE_ACCESS', None)
sys.path.insert(0, str(TMP))

from fastapi.testclient import TestClient  # noqa: E402
from PIL import Image  # noqa: E402

from open_webui.main import app  # noqa: E402
from open_webui.models.access_grants import AccessGrants  # noqa: E402
from open_webui.models.chats import Chats  # noqa: E402
from open_webui.models.config import Config  # noqa: E402
from open_webui.models.files import FileForm, Files  # noqa: E402
from open_webui.models.folders import FolderForm, Folders  # noqa: E402
from open_webui.models.knowledge import KnowledgeForm, Knowledges  # noqa: E402
from open_webui.models.models import ModelForm, Models  # noqa: E402
from open_webui.models.notes import NoteForm, Notes  # noqa: E402
from open_webui.models.users import Users  # noqa: E402
from open_webui.retrieval import utils as RU  # noqa: E402
from open_webui.tools import builtin as TB  # noqa: E402
from open_webui.tools import knowledge_fs as KFS  # noqa: E402
from open_webui.utils.access_control import files as AF  # noqa: E402
from open_webui.utils.auth import create_token  # noqa: E402

SECRET = 'synthetic-secret-text'
IMG = '00000000-0000-4000-8000-000000000001'
client = TestClient(app, raise_server_exceptions=False)
LOOP = asyncio.new_event_loop()
run = LOOP.run_until_complete


def seed():
    users = {}
    for uid, role in (('admin-1', 'admin'), ('kid-1', 'user')):
        users[uid] = run(Users.insert_new_user(uid, uid, f'{uid}@example.invalid', '/user.png', role))
    path = TMP / 'data' / 'synthetic.png'
    Image.new('RGB', (64, 64), 'white').save(path)
    for fid, owner, p, ctype in (
        ('kidfile', 'kid-1', str(TMP / 'data' / 'synthetic.png'), 'text/plain'),
        (IMG, 'kid-1', str(path), 'image/png'),
        ('adminfile', 'admin-1', str(path), 'text/plain'),
    ):
        run(Files.insert_new_file(owner, FileForm(id=fid, filename=f'{fid}.txt', path=p,
                                                  data={'content': SECRET if owner == 'kid-1' else 'own'},
                                                  meta={'content_type': ctype})))
    kbs = {}
    for owner, fid in (('kid-1', 'kidfile'), ('admin-1', 'adminfile')):
        kb = run(Knowledges.insert_new_knowledge(owner, KnowledgeForm(name=f'kb-{owner}', description='d')))
        run(Knowledges.add_file_to_knowledge_by_id(kb.id, fid, owner))
        kbs[owner] = kb.id
    folder = run(Folders.insert_new_folder('kid-1', FolderForm(name='kidfolder', data={'files': [{'type': 'file', 'id': 'kidfile'}]})))
    return users, kbs, folder.id


USERS, KBS, KID_FOLDER = seed()


def http(method, url, uid='admin-1', **kw):
    head = {'Authorization': 'Bearer ' + create_token(data={'id': uid})}
    return client.request(method, url, headers=head, **kw)


def model(mid, knowledge=None, background=None):
    meta = {'description': 'd'}
    if knowledge:
        meta['knowledge'] = knowledge
    if background:
        meta['background_image_url'] = f'/api/v1/files/{background}/content'
    return {'id': mid, 'base_model_id': 'base', 'name': mid, 'meta': meta, 'params': {}, 'access_grants': []}


def user_dict(uid):
    return USERS[uid].model_dump()


class RemainingWays(unittest.TestCase):
    def test_1_attach_foreign_file_to_own_model(self):
        attach = [{'type': 'file', 'id': 'kidfile'}]
        self.assertEqual(http('POST', '/api/v1/models/create', json=model('m-own', attach)).status_code, 403)
        self.assertEqual(http('POST', '/api/v1/models/create', json=model('m-two')).status_code, 200)
        self.assertEqual(
            http('POST', '/api/v1/models/model/update', json=model('m-two', attach)).status_code, 403
        )
        http('POST', '/api/v1/models/import', json={'models': [model('m-imp', attach)]})
        got = http('GET', '/api/v1/files/kidfile')
        self.assertEqual(got.status_code, 404)
        self.assertNotIn(SECRET, got.text)

    def test_1_own_file_on_own_model_still_works(self):
        own = [{'type': 'file', 'id': 'adminfile'}]
        self.assertEqual(http('POST', '/api/v1/models/create', json=model('m-mine', own)).status_code, 200)

    def test_2_models_sync_attach_foreign_file(self):
        attach = [{'type': 'file', 'id': 'kidfile'}]
        run(Models.insert_new_model(ModelForm(**model('m-stays')), 'admin-1'))
        now = {'user_id': 'admin-1', 'created_at': 1, 'updated_at': 1, 'is_active': True}
        body = {'models': [{**model('m-sync', attach), **now}]}
        status = http('POST', '/api/v1/models/sync', json=body).status_code
        got = http('GET', '/api/v1/files/kidfile')
        self.assertEqual(got.status_code, 404)
        self.assertNotIn(SECRET, got.text)
        self.assertEqual(status, 403)
        # refused as a whole: nothing written, and the models not in the list are not wiped
        self.assertIsNone(run(Models.get_model_by_id('m-sync')))
        self.assertIsNotNone(run(Models.get_model_by_id('m-stays')))

    def test_2_models_sync_own_file_still_works(self):
        current = http('GET', '/api/v1/models/export').json()
        now = {'user_id': 'admin-1', 'created_at': 1, 'updated_at': 1, 'is_active': True}
        body = {'models': current + [{**model('m-sync-own', [{'type': 'file', 'id': 'adminfile'}]), **now}]}
        self.assertEqual(http('POST', '/api/v1/models/sync', json=body).status_code, 200)
        self.assertIsNotNone(run(Models.get_model_by_id('m-sync-own')))

    def test_5_admin_cannot_share_foreign_file_through_own_chat(self):
        chat = self._shared_chat('admin-1', ['kidfile', 'adminfile'])
        got = http('GET', '/api/v1/files/kidfile', uid='kid-2')
        self.assertEqual(got.status_code, 404)
        self.assertNotIn(SECRET, got.text)
        self.assertEqual(run(Chats.get_shared_chat_ids_by_file_id('kidfile')), [])
        # the admin's own file in the same message is still shared
        self.assertEqual(run(Chats.get_shared_chat_ids_by_file_id('adminfile')), [chat])
        self.assertEqual(http('GET', '/api/v1/files/adminfile', uid='kid-2').status_code, 200)

    def test_5_owner_can_still_share_own_file_through_chat(self):
        self._shared_chat('kid-1', ['ownshare'])
        self.assertEqual(http('GET', '/api/v1/files/ownshare', uid='kid-2').status_code, 200)

    def _shared_chat(self, owner, file_ids):
        if not run(Users.get_user_by_id('kid-2')):
            run(Users.insert_new_user('kid-2', 'kid-2', 'kid-2@example.invalid', '/user.png', 'user'))
        if 'ownshare' in file_ids:
            run(Files.insert_new_file(owner, FileForm(id='ownshare', filename='o.txt', path='',
                                                      data={'content': 'own'}, meta={})))
        res = http('POST', '/api/v1/chats/new', uid=owner, json={'chat': {'title': 't', 'messages': []}})
        self.assertEqual(res.status_code, 200)
        chat_id = res.json()['id']
        # what /api/chat/completions does with the files of a user message
        run(Chats.insert_chat_files(chat_id, 'msg-1', file_ids, owner))
        self.assertEqual(run(Chats.get_shared_chat_ids_by_file_id(file_ids[0])), [])
        if not run(Users.get_user_by_id(owner)).role == 'admin':
            run(Config.upsert({'user.permissions': {'chat': {'share': True}}}))
        self.assertEqual(http('POST', f'/api/v1/chats/{chat_id}/share', uid=owner).status_code, 200)
        grants = {'access_grants': [{'principal_type': 'user', 'principal_id': 'kid-2', 'permission': 'read'}]}
        run(AccessGrants.set_access_grants('shared_chat', chat_id, grants['access_grants']))
        return chat_id

    def _chat_shared_by_owner(self, fid):
        run(Files.insert_new_file('kid-1', FileForm(id=fid, filename=f'{fid}.txt', path='',
                                                    data={'content': SECRET}, meta={})))
        chat = self._shared_chat('kid-1', [fid])
        run(AccessGrants.set_access_grants('shared_chat', chat, []))
        return chat

    def test_6_admin_cannot_rewrite_grants_on_foreign_chat(self):
        chat = self._chat_shared_by_owner('grantfile')
        grants = {'access_grants': [{'principal_type': 'user', 'principal_id': 'admin-1', 'permission': 'read'}]}
        status = http('POST', f'/api/v1/chats/shared/{chat}/access/update', json=grants).status_code
        got = http('GET', '/api/v1/files/grantfile')
        self.assertEqual(got.status_code, 404)
        self.assertNotIn(SECRET, got.text)
        self.assertEqual(status, 404)
        self.assertEqual(run(AccessGrants.get_grants_by_resource('shared_chat', chat)), [])
        self.assertEqual(http('GET', f'/api/v1/chats/shared/{chat}/access').status_code, 404)

    def test_6_owner_still_manages_own_sharing(self):
        chat = self._chat_shared_by_owner('ownerfile')
        url = f'/api/v1/chats/shared/{chat}/access'
        grants = {'access_grants': [{'principal_type': 'user', 'principal_id': 'kid-2', 'permission': 'read'}]}
        self.assertEqual(http('POST', url + '/update', uid='kid-1', json=grants).status_code, 200)
        self.assertEqual([g['principal_id'] for g in http('GET', url, uid='kid-1').json()], ['kid-2'])
        self.assertEqual(http('GET', '/api/v1/files/ownerfile', uid='kid-2').status_code, 200)

    def test_7_models_sync_unchanged_foreign_background(self):
        now = {'user_id': 'kid-1', 'created_at': 1, 'updated_at': 1, 'is_active': True}
        for mid, sent in (('m-bg-same', IMG), ('m-bg-omitted', None)):
            with self.subTest(model=mid):
                run(Models.insert_new_model(ModelForm(**model(mid, background=IMG)), 'kid-1'))
                body = {'models': [{**model(mid, background=sent), **now}]}
                status = http('POST', '/api/v1/models/sync', json=body).status_code
                self.assertEqual(http('GET', f'/api/v1/files/{IMG}/content').status_code, 404)
                self.assertEqual(status, 403)
                self.assertEqual(run(Models.get_model_by_id(mid)).user_id, 'kid-1')

    def test_8_switch_on_restores_admin_access(self):
        mods = [AF, TB, KFS, RU, sys.modules['open_webui.routers.knowledge'], sys.modules['open_webui.routers.models'],
                sys.modules['open_webui.routers.chats']]
        patches = [mock.patch.object(m, 'ENABLE_ADMIN_FILE_ACCESS', True) for m in mods]
        for p in patches:
            p.start()
            self.addCleanup(p.stop)
        self.assertEqual(http('GET', f"/api/v1/knowledge/{KBS['kid-1']}/export").status_code, 200)
        chat = self._chat_shared_by_owner('onfile')
        self.assertEqual(http('GET', f'/api/v1/chats/shared/{chat}/access').status_code, 200)
        self.assertIn(SECRET, run(TB.view_file('kidfile', __request__=_Request(), __user__=user_dict('admin-1'))))
        attach = [{'type': 'file', 'id': 'kidfile'}]
        self.assertEqual(http('POST', '/api/v1/models/create', json=model('m-on', attach)).status_code, 200)
        run(Models.delete_model_by_id('m-on'))
        with mock.patch.object(sys.modules['open_webui.config'], 'ENABLE_ADMIN_FILE_ACCESS', True):
            res = http('POST', '/api/v1/chats/new', json={'chat': {'title': 't', 'messages': []}})
            self.assertTrue(run(Chats.insert_chat_files(res.json()['id'], 'msg-on', ['kidfile'], 'admin-1')))
            run(Chats.delete_chat_file(res.json()['id'], 'kidfile'))

    def test_9_delete_all_and_resets_refused(self):
        for method, url in (('DELETE', '/api/v1/files/all'), ('POST', '/api/v1/retrieval/reset/uploads'),
                            ('POST', '/api/v1/retrieval/reset/db')):
            with self.subTest(url=url):
                self.assertEqual(http(method, url).status_code, 403)
        self.assertIsNotNone(run(Files.get_file_by_id('kidfile')))
        self.assertIsNotNone(run(Knowledges.get_knowledge_by_id(KBS['kid-1'])))

    def test_3_native_view_tools(self):
        admin = user_dict('admin-1')
        for name, coro in (
            ('view_file', TB.view_file('kidfile', __request__=None, __user__=admin)),
            ('view_knowledge_file', TB.view_knowledge_file('kidfile', __request__=None, __user__=admin)),
        ):
            with self.subTest(tool=name):
                self.assertNotIn(SECRET, run(coro))
        self.assertFalse(run(TB._has_read_access_to_file(run(Files.get_file_by_id('kidfile')), admin)))
        self.assertIn('own', run(TB.view_file('adminfile', __request__=_Request(), __user__=admin)))

    def test_3_knowledge_fs(self):
        ids = [k[0] for k in run(KFS._get_accessible_kb_ids(user_dict('admin-1'), None, KBS['kid-1']))]
        self.assertEqual(ids, [])
        ids = [k[0] for k in run(KFS._get_accessible_kb_ids(user_dict('admin-1'), [{'type': 'collection', 'id': KBS['kid-1']}]))]
        self.assertEqual(ids, [])

    def test_3_knowledge_export(self):
        self.assertEqual(http('GET', f"/api/v1/knowledge/{KBS['kid-1']}/export").status_code, 403)
        self.assertEqual(http('GET', f"/api/v1/knowledge/{KBS['admin-1']}/export").status_code, 200)

    def test_3_cross_user_knowledge_search(self):
        got = run(RU.filter_accessible_collections({KBS['kid-1'], KBS['admin-1'], 'scratch'}, USERS['admin-1']))
        self.assertEqual(got, {KBS['admin-1'], 'scratch'})
        # upload, reindex and maintenance write into a base without reading it back
        got = run(RU.filter_accessible_collections({KBS['kid-1']}, USERS['admin-1'], access_type='write'))
        self.assertEqual(got, {KBS['kid-1']})
        body = {'collection_names': [KBS['kid-1']], 'query': 'synthetic'}
        self.assertEqual(http('POST', '/api/v1/retrieval/query/collection', json=body).status_code, 403)

    def test_3_chat_items(self):
        for item in ({'type': 'collection', 'id': KBS['kid-1'], 'context': 'full'},
                     {'type': 'folder', 'id': KID_FOLDER}):
            with self.subTest(item=item['type']):
                items = [item]
                if item['type'] == 'folder':
                    items.append({'type': 'file', 'id': 'kidfile', 'context': 'full'})
                self.assertNotIn(SECRET, json.dumps(run(_sources(items)), default=str))

    def test_10_note_and_chat_items_in_retrieval(self):
        kid_note, kid_chat, own_note = _notes_and_chat()
        for item in ({'type': 'note', 'id': kid_note}, {'type': 'chat', 'id': kid_chat}):
            with self.subTest(item=item['type']):
                self.assertNotIn(SECRET, json.dumps(run(_sources([item])), default=str))
                with mock.patch.object(RU, 'ENABLE_ADMIN_FILE_ACCESS', True):
                    self.assertIn(SECRET, json.dumps(run(_sources([item])), default=str))
        self.assertIn('own-note', json.dumps(run(_sources([{'type': 'note', 'id': own_note}])), default=str))

    def test_10_note_tools(self):
        kid_note, _, own_note = _notes_and_chat()
        admin = user_dict('admin-1')
        attached = [{'type': 'note', 'id': kid_note}]
        calls = (
            ('view_note', lambda: TB.view_note(kid_note, __request__=_Request(), __user__=admin)),
            ('list_knowledge', lambda: TB.list_knowledge(
                __request__=_Request(), __user__=admin, __model_knowledge__=attached)),
            ('query_knowledge_files', lambda: TB.query_knowledge_files(
                'synthetic', __request__=_Request(), __user__=admin, __model_knowledge__=attached)),
        )
        with mock.patch.object(app.state, 'EMBEDDING_FUNCTION', mock.AsyncMock(return_value=[[0.0]]), create=True):
            for name, call in calls:
                with self.subTest(tool=name):
                    self.assertNotIn(kid_note if name == 'list_knowledge' else SECRET, run(call()))
                    with mock.patch.object(TB, 'ENABLE_ADMIN_FILE_ACCESS', True):
                        self.assertIn(kid_note if name == 'list_knowledge' else SECRET, run(call()))
        self.assertIn('own-note', run(TB.view_note(own_note, __request__=_Request(), __user__=admin)))

    def test_10_no_bare_admin_note_read_left_in_overlay(self):
        bare = re.compile(r"(user\.role|user_role|get\('role'\)) == 'admin'\s+or note\.user_id")
        for f in sorted((BIJLAGEN / 'files').glob('open_webui--*.py')):
            with self.subTest(file=f.name):
                self.assertIsNone(bare.search(f.read_text()))

    def test_11_knowledge_file_names(self):
        kb = KBS['kid-1']
        for url in (f'/api/v1/knowledge/{kb}/files', f'/api/v1/knowledge/{kb}/files/pending'):
            with self.subTest(url=url):
                got = http('GET', url)
                self.assertIn(got.status_code, (400, 401, 403, 404))
                self.assertNotIn('kidfile', got.text)
        own = http('GET', f"/api/v1/knowledge/{KBS['admin-1']}/files")
        self.assertEqual(own.status_code, 200)
        self.assertIn('adminfile', own.text)
        self.assertIn('kidfile', http('GET', f'/api/v1/knowledge/{kb}/files', uid='kid-1').text)

    def test_11_knowledge_file_names_in_write_answers(self):
        kb = run(Knowledges.insert_new_knowledge('kid-1', KnowledgeForm(name='names', description='d')))
        run(Files.insert_new_file('kid-1', FileForm(id='namedfile', filename='namedfile.txt', path='', data={}, meta={})))
        run(Knowledges.add_file_to_knowledge_by_id(kb.id, 'namedfile', 'kid-1'))
        url = f'/api/v1/knowledge/{kb.id}'
        sync = http('POST', url + '/sync/diff', json={'manifest': []})
        self.assertEqual(sync.status_code, 403)
        self.assertNotIn('namedfile', sync.text)
        for path, body in (('/update', {'name': 'names', 'description': 'd'}), ('/access/update', {'access_grants': []})):
            with self.subTest(route=path):
                got = http('POST', url + path, json=body)
                self.assertEqual(got.status_code, 200)
                self.assertNotIn('namedfile', got.text)
        with mock.patch.object(sys.modules['open_webui.routers.knowledge'], 'ENABLE_ADMIN_FILE_ACCESS', True):
            self.assertIn('namedfile', http('POST', url + '/sync/diff', json={'manifest': []}).text)
            self.assertIn('namedfile', http('GET', url + '/files').text)

    def test_3_folder_files(self):
        entries = [{'type': 'file', 'id': 'kidfile'}, {'type': 'collection', 'id': KBS['kid-1']},
                   {'type': 'file', 'id': 'adminfile'}]
        got = run(AF.get_accessible_folder_files(entries, USERS['admin-1']))
        self.assertEqual([e['id'] for e in got], ['adminfile'])
        body = {'name': 'mine', 'data': {'files': entries[:1]}}
        self.assertEqual(http('POST', '/api/v1/folders/', json=body).status_code, 403)

    def test_3_model_background_image(self):
        res = http('POST', '/api/v1/models/create', json=model('m-bg', background=IMG))
        self.assertEqual(res.status_code, 403)
        run(Models.insert_new_model(ModelForm(**model('m-kid', background=IMG)), 'kid-1'))
        res = http('GET', '/api/v1/models/export?ids=m-kid')
        self.assertEqual(res.status_code, 200)
        self.assertFalse(res.json()[0].get('background_image_data'))

    def test_4_knowledge_reset_keeps_foreign_file(self):
        kb = run(Knowledges.insert_new_knowledge('kid-1', KnowledgeForm(name='reset', description='d')))
        run(Files.insert_new_file('kid-1', FileForm(id='keep', filename='keep.txt', path='', data={}, meta={})))
        run(Knowledges.add_file_to_knowledge_by_id(kb.id, 'keep', 'kid-1'))
        http('POST', f'/api/v1/knowledge/{kb.id}/reset')
        self.assertIsNotNone(run(Files.get_file_by_id('keep')))


class _Request:
    app = app


def _notes_and_chat():
    note = run(Notes.insert_new_note('kid-1', NoteForm(title='n', data={'content': {'md': SECRET}}, access_grants=[])))
    own = run(Notes.insert_new_note('admin-1', NoteForm(title='o', data={'content': {'md': 'own-note'}}, access_grants=[])))
    msg = {'id': 'm1', 'parentId': None, 'role': 'user', 'content': SECRET}
    res = http('POST', '/api/v1/chats/new', uid='kid-1',
               json={'chat': {'title': 't', 'history': {'currentId': 'm1', 'messages': {'m1': msg}}}})
    return note.id, res.json()['id'], own.id


async def _sources(items):
    async def embed(*a, **kw):
        return [[0.0]]

    return await RU.get_sources_from_items(
        request=_Request(), items=items, queries=['synthetic'], embedding_function=embed, k=1,
        reranking_function=None, k_reranker=1, r=0.0, hybrid_bm25_weight=0.0, hybrid_search=False,
        full_context=False, user=USERS['admin-1'],
    )


if __name__ == '__main__':
    try:
        unittest.main()
    finally:
        shutil.rmtree(TMP, ignore_errors=True)
