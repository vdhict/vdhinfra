"""F11 (tsk-2026-11-28-202): with ENABLE_ADMIN_FILE_ACCESS off, role admin gets no file of another user by id.

Run with the Python of an Open WebUI 0.11.4 install (the vendor the overlay is pinned to):
    <venv>/bin/python -I hack/ops/test_owui_admin_file_access.py [--bijlagen DIR]
Builds a throwaway copy of the package with the overlay on top; only synthetic users and files.
"""
import asyncio
import importlib.util
import os
import shutil
import sys
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace as NS
from unittest import mock

BIJLAGEN = Path(__file__).resolve().parents[2] / 'kubernetes/main/apps/family-ai/open-webui/app/bijlagen'
if '--bijlagen' in sys.argv:
    i = sys.argv.index('--bijlagen')
    BIJLAGEN = Path(sys.argv[i + 1])
    del sys.argv[i : i + 2]
TMP = Path(tempfile.mkdtemp(prefix='f11-'))
VENDOR = Path(importlib.util.find_spec('open_webui').submodule_search_locations[0])
shutil.copytree(VENDOR, TMP / 'open_webui', ignore=shutil.ignore_patterns('__pycache__', 'frontend', 'static'))
for f in (BIJLAGEN / 'files').iterdir():
    if f.suffix != '.py':
        continue
    parts = f.name.split('--')
    dest = TMP.joinpath(*parts)
    dest.parent.mkdir(parents=True, exist_ok=True)
    shutil.copy(f, dest)
os.environ.update(DATA_DIR=str(TMP / 'data'), WEBUI_SECRET_KEY='test-only', ENV='test')
os.environ.pop('ENABLE_ADMIN_FILE_ACCESS', None)
(TMP / 'data').mkdir()
sys.path.insert(0, str(TMP))

from fastapi import HTTPException  # noqa: E402

from open_webui.routers import files as R  # noqa: E402
from open_webui.retrieval import utils as RU  # noqa: E402
from open_webui.routers import knowledge as K  # noqa: E402
from open_webui.routers import retrieval as RT  # noqa: E402
from open_webui.utils import files as UF  # noqa: E402

ADMIN = NS(id='admin-1', role='admin')
OWNER = NS(id='kid-1', role='user')
FILE = NS(id='f1', user_id='kid-1', filename='a.txt', path=None, hash=None, data={'content': 'synthetic'}, meta={})


def call(fn, user):
    kw = {'id': 'f1', 'user': user, 'db': None}
    if fn.__name__ == 'update_file_data_content_by_id':
        kw.update(request=None, form_data=NS(content='x'))
    if fn.__name__ == 'rename_file_by_id':
        kw.update(request=None, form_data=NS(filename='b.txt'))
    if fn.__name__ == 'delete_file_by_id':
        kw.update(request=None)
    if fn.__name__ == 'get_file_process_status':
        kw.update(stream=False)
        del kw['db']
    if 'attachment' in fn.__code__.co_varnames[: fn.__code__.co_argcount]:
        kw.update(attachment=False)
    return asyncio.run(fn(**kw))


def routes():
    out = []
    for route in R.router.routes:
        if '{id}' in route.path:
            out.append((sorted(route.methods)[0], route.path, route.endpoint))
    return out


class AdminFileAccess(unittest.TestCase):
    def setUp(self):
        self.files = mock.MagicMock()
        self.files.get_file_by_id = mock.AsyncMock(return_value=FILE)
        for name in ('update_file_name_by_id', 'delete_file_by_id'):
            setattr(self.files, name, mock.AsyncMock(return_value=None))
        self.users = mock.MagicMock()
        self.users.get_user_by_id = mock.AsyncMock(return_value=NS(role='admin'))
        for p in (
            mock.patch.object(R, 'Files', self.files),
            mock.patch.object(R, 'Users', self.users),
            mock.patch.object(R, 'has_access_to_file', mock.AsyncMock(return_value=False)),
        ):
            p.start()
            self.addCleanup(p.stop)

    def test_admin_refused_on_every_id_route(self):
        self.assertEqual(len(routes()), 9)
        for method, path, fn in routes():
            with self.subTest(route=f'{method} {path}'):
                with self.assertRaises(HTTPException) as e:
                    call(fn, ADMIN)
                self.assertEqual(e.exception.status_code, 404)
        self.files.update_file_name_by_id.assert_not_called()
        self.files.delete_file_by_id.assert_not_called()

    def test_owner_and_switch_on_still_open(self):
        by_id = next(fn for _, path, fn in routes() if path == '/{id}')
        self.assertIs(call(by_id, OWNER), FILE)
        with mock.patch.object(R, 'ENABLE_ADMIN_FILE_ACCESS', True, create=True):
            self.assertIs(call(by_id, ADMIN), FILE)

    def test_admin_list_search_count_only_own(self):
        self.files.get_file_list = mock.AsyncMock(return_value=NS(items=[]))
        self.files.search_files = mock.AsyncMock(return_value=[NS(data={})])
        self.files.count_files_by_user_id = mock.AsyncMock(return_value=0)
        calls = (
            (R.list_files, dict(page=1, content=True), self.files.get_file_list),
            (R.search_files, dict(filename='*', content=True, skip=0, limit=10), self.files.search_files),
            (R.count_files, {}, self.files.count_files_by_user_id),
        )
        for fn, kw, store in calls:
            with self.subTest(route=fn.__name__):
                asyncio.run(fn(user=ADMIN, db=None, **kw))
                self.assertEqual(store.call_args.kwargs['user_id'], 'admin-1')
                with mock.patch.object(R, 'ENABLE_ADMIN_FILE_ACCESS', True, create=True):
                    asyncio.run(fn(user=ADMIN, db=None, **kw))
                self.assertIsNone(store.call_args.kwargs['user_id'])

    def _maintenance(self, run):
        # Real process_file up to its file lookup; 'found' records whether the file would be processed.
        kb = NS(id='kb1', user_id='admin-1', meta={}, type=None, data={}, model_dump=lambda: {})
        kbs = mock.MagicMock()
        kbs.get_knowledge_bases = mock.AsyncMock(return_value=[kb])
        kbs.get_knowledge_by_id = mock.AsyncMock(return_value=kb)
        kbs.get_files_by_id = mock.AsyncMock(return_value=[FILE])
        kbs.has_file = mock.AsyncMock(return_value=True)
        kbs.get_file_metadatas_by_id = mock.AsyncMock(return_value=[])
        files = mock.MagicMock()
        files.get_file_by_id = mock.AsyncMock(return_value=FILE)
        files.get_file_by_id_and_user_id = mock.AsyncMock(return_value=None)
        found = []

        class Stop(Exception):
            pass

        async def validate(names, user, access_type):
            found.append(names)
            raise Stop('lookup passed')

        vdb = mock.AsyncMock()
        with mock.patch.object(K, 'Knowledges', kbs), mock.patch.object(K, 'Files', files), mock.patch.object(
            RT, 'Files', files
        ), mock.patch.object(K, 'ASYNC_VECTOR_DB_CLIENT', vdb), mock.patch.object(
            K, 'is_external_knowledge', lambda kb: False
        ), mock.patch.object(K, 'publish_event', mock.AsyncMock()), mock.patch.object(
            RT, 'get_retrieval_config', mock.AsyncMock()
        ), mock.patch.object(RT, '_validate_collection_access', validate):
            try:
                asyncio.run(run())
            except HTTPException:
                pass
            # Outside maintenance the same admin still gets 404 on the foreign file.
            with self.assertRaises(HTTPException) as e:
                asyncio.run(RT.process_file(request=None, form_data=NS(file_id='f1'), user=ADMIN, db=None))
        self.assertEqual(e.exception.status_code, 404)
        self.assertEqual(found, [['kb1']])

    def test_admin_reindex_keeps_foreign_files(self):
        self._maintenance(lambda: K.reindex_knowledge_files(request=None, user=ADMIN, db=None))

    def test_admin_knowledge_file_update_keeps_foreign_file(self):
        self._maintenance(
            lambda: K.update_file_from_knowledge_by_id(
                request=None, id='kb1', form_data=NS(file_id='f1'), user=ADMIN, db=None
            )
        )

    def test_admin_no_foreign_file_collection(self):
        async def access(file_id, access_type, user, **kw):
            return file_id == 'own'

        with mock.patch.object(RU, 'has_access_to_file', access):
            got = asyncio.run(RU.filter_accessible_collections({'file-own', 'file-f1', 'kb1'}, ADMIN))
        self.assertEqual(got, {'file-own', 'kb1'})

    def test_admin_no_foreign_image_inline(self):
        image = NS(id='f1', user_id='kid-1', path='/nonexistent', meta={'content_type': 'image/png'})
        files = mock.MagicMock()
        files.get_file_by_id = mock.AsyncMock(return_value=image)
        storage = mock.MagicMock()
        with mock.patch.object(UF, 'Files', files), mock.patch.object(UF, 'Storage', storage), mock.patch.object(
            UF, 'has_access_to_file', mock.AsyncMock(return_value=False)
        ):
            self.assertIsNone(asyncio.run(UF.get_image_base64_from_file_id('f1', user=ADMIN)))
        storage.get_file.assert_not_called()

    def test_admin_cannot_pull_foreign_file_into_knowledge(self):
        kb = NS(id='kb1', user_id='admin-1', meta={})
        kbs = mock.MagicMock()
        kbs.get_knowledge_by_id = mock.AsyncMock(return_value=kb)
        files = mock.MagicMock()
        files.get_file_by_id = mock.AsyncMock(return_value=FILE)
        process = mock.AsyncMock()
        with mock.patch.object(K, 'Knowledges', kbs), mock.patch.object(K, 'Files', files), mock.patch.object(
            K, 'has_access_to_file', mock.AsyncMock(return_value=False)
        ), mock.patch.object(K, 'process_file', process), mock.patch.object(K, '_verify_directory_in_knowledge', mock.AsyncMock()):
            with self.assertRaises(HTTPException) as e:
                asyncio.run(
                    K.add_file_to_knowledge_by_id(
                        request=None, id='kb1', form_data=NS(file_id='f1', directory_id=None), user=ADMIN, db=None
                    )
                )
        self.assertEqual(e.exception.status_code, 403)
        process.assert_not_called()

    def test_admin_cannot_process_foreign_file(self):
        files = mock.MagicMock()
        files.get_file_by_id = mock.AsyncMock(return_value=FILE)
        files.get_file_by_id_and_user_id = mock.AsyncMock(return_value=None)
        with mock.patch.object(RT, 'Files', files), mock.patch.object(RT, 'get_retrieval_config', mock.AsyncMock()):
            with self.assertRaises(HTTPException) as e:
                asyncio.run(RT.process_file(request=None, form_data=NS(file_id='f1'), user=ADMIN, db=None))
        self.assertEqual(e.exception.status_code, 404)
        files.get_file_by_id.assert_not_called()


if __name__ == '__main__':
    try:
        unittest.main()
    finally:
        shutil.rmtree(TMP, ignore_errors=True)
