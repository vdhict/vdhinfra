"""The one-off F11 Job: manifests, and run.py against a throwaway Open WebUI 0.11.4 with synthetic data.

    python3 -m unittest hack/family-ai/test_f11_proef_job.py            (manifests only)
    <venv>/bin/python -I hack/family-ai/test_f11_proef_job.py [--bijlagen DIR]   (also the real app)

The third run also checks knowledge names and descriptions (vdhinfra#755).
"""
import asyncio
import contextlib
import importlib.util
import io
import json
import os
import shutil
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[2]
TEAMTEST = ROOT / 'kubernetes/main/apps/family-ai/teamtest'
JOB = TEAMTEST / 'f11-proef'
BIJLAGEN = ROOT / 'kubernetes/main/apps/family-ai/open-webui/app/bijlagen'
if '--bijlagen' in sys.argv:
    i = sys.argv.index('--bijlagen')
    BIJLAGEN = Path(sys.argv[i + 1])
    del sys.argv[i : i + 2]
HAS_APP = importlib.util.find_spec('open_webui') is not None
MADE = {'user': 'U', 'file': 'F', 'chat': 'C', 'note': 'N', 'knowledge': 'K', 'markers': ('name123', 'desc456')}
KNOWLEDGE = ('knowledge_list', 'knowledge_search', 'knowledge_get', 'knowledge_files',
             'knowledge_file_search', 'knowledge_query', 'knowledge_preview')
EMAIL, PASSWORD = 'admin@example.invalid', 'synthetic-Admin-pw-1!'


def load_script():
    spec = importlib.util.spec_from_file_location('f11_run', JOB / 'run.py')
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


class Manifests(unittest.TestCase):
    def test_job_sets_no_f11_skip(self):
        import yaml

        job = yaml.safe_load((JOB / 'job.yaml').read_text())
        self.assertEqual(job['metadata']['name'], 'owui-f11-proef-3')
        env = job['spec']['template']['spec']['containers'][0]['env']
        self.assertNotIn('F11_SKIP', [var['name'] for var in env])

    def test_total_for_configured_skip_and_missing_knowledge(self):
        script = load_script()
        script.signin = mock.Mock(return_value='admin')
        for name in ('leftovers', 'create_data', 'sweep', 'remove_user'):
            setattr(script, name, mock.Mock(return_value=None))
        script.test_users = mock.Mock(return_value=[])

        def create_user(admin, made):
            made['user'] = 'U'
            if created:
                made['knowledge'] = 'K'
            return 'owner'

        script.create_user = create_user
        script.checks = mock.Mock(return_value=[])
        script.say = mock.Mock()
        for created, skip, status, code, total, passes in (
            (False, '', 403, 2, 'total_fail', 2),
            (True, '', 403, 0, 'total_pass', 2),
            (True, 'chat_export', 403, 0, 'total_partial', 1),
            (True, 'chat_export', 500, 2, 'total_fail', 0),
        ):
            with self.subTest(total=total), mock.patch.dict(os.environ, F11_SKIP=skip), mock.patch('signal.signal'):
                script.call = mock.Mock(return_value=(status, b''))
                self.assertEqual(script.main(), code)
                script.say.assert_called_with(total, 'invalid' if code else 'pass', passes)

    def test_job_is_one_shot_and_locked_down(self):
        job = (JOB / 'job.yaml').read_text()
        for needle in ('backoffLimit: 0', 'automountServiceAccountToken: false', 'readOnlyRootFilesystem: true',
                       'runAsNonRoot: true', 'drop: ["ALL"]', 'python3", "-I"'):
            self.assertIn(needle, job)
        self.assertIn('path: ./kubernetes/main/apps/family-ai/teamtest/f11-proef',
                      (TEAMTEST / 'install.yaml').read_text())

    def test_admin_only_reads_family_data(self):
        script = load_script()
        rows = script.checks(MADE, 'marker', 'f.txt')
        for name, method, path, _, _ in rows:
            self.assertTrue(method == 'GET' or path.startswith('/api/v1/retrieval/query/'), name)

    def test_knowledge_responses(self):
        script = load_script()
        for name in KNOWLEDGE:
            with self.subTest(name=name):
                for marker in MADE['markers']:
                    self.assertEqual(script.knowledge_result(name, 200, marker.encode(), MADE, ()), 'open')
                for raw in (b'not JSON', b'null', b'{}', b'{"detail":"error"}'):
                    self.assertEqual(script.knowledge_result(name, 200, raw, MADE, ()), 'invalid')
        for name, valid, malformed in (
            ('knowledge_preview', {'knowledge': {'items': [], 'total': 1}}, {'knowledge': {'items': {}}}),
            ('knowledge_query', {'documents': [[]]}, {'documents': ['wrong']}),
        ):
            for status, body, expected in ((200, valid, 'pass'), (200, malformed, 'invalid'),
                                           (403, {}, 'pass'), (400, {}, 'invalid'), (404, {}, 'invalid'),
                                           (500, valid, 'invalid')):
                with self.subTest(name=name, status=status):
                    raw = json.dumps(body).encode()
                    self.assertEqual(script.knowledge_result(name, status, raw, MADE, ()), expected)


if HAS_APP:
    TMP = Path(tempfile.mkdtemp(prefix='f11proef-'))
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
        USE_SLIM_DOCKER='false',
        OFFLINE_MODE='true',
        RAG_EMBEDDING_ENGINE='openai',
        VECTOR_DB='chroma',
        BYPASS_EMBEDDING_AND_RETRIEVAL='false',
        ENABLE_OLLAMA_API='false',
        ENABLE_OPENAI_API='false',
        DATABASE_ENABLE_SESSION_SHARING='true',
        # as in the deployment
        ENABLE_ADMIN_CHAT_ACCESS='false',
        ENABLE_ADMIN_EXPORT='false',
        ENABLE_ADMIN_FILE_ACCESS='false',
        USER_PERMISSIONS_CHAT_FILE_UPLOAD='false',
        USER_PERMISSIONS_WORKSPACE_KNOWLEDGE_ACCESS='True',
    )
    os.environ.pop('DATABASE_TYPE', None)
    sys.path.insert(0, str(TMP))
    if sys.platform == 'darwin':
        sys.modules['torch'] = sys.modules['transformers'] = None

    from httpx import ASGITransport, AsyncClient
    from open_webui.main import app
    from open_webui.models.auths import Auths
    from open_webui.models.groups import GroupForm, Groups
    from open_webui.models.users import Users
    from open_webui.retrieval import utils as retrieval_utils
    from open_webui.routers import files as files_router
    from open_webui.routers import groups, knowledge
    from open_webui.routers import retrieval as retrieval_router
    from open_webui.utils.auth import get_password_hash

    client = AsyncClient(transport=ASGITransport(app=app), base_url='http://testserver')
    loop = asyncio.new_event_loop()
    run = loop.run_until_complete

    async def embed(text, prefix=None, user=None):
        return [[1.0, 0.0, 0.0] for _ in text] if isinstance(text, list) else [1.0, 0.0, 0.0]

    # normally set at startup, which the in-process transport skips
    app.state.ef = app.state.rf = app.state.RERANKING_FUNCTION = None
    app.state.main_loop = loop
    app.state.EMBEDDING_FUNCTION = embed
    retrieval_router.get_embedding_function = lambda *a, **k: embed  # upload builds its own
    ADMIN = run(Auths.insert_new_auth(EMAIL, run(get_password_hash(PASSWORD)), 'Admin', '/user.png', 'admin'))
    run(Groups.insert_new_group(ADMIN.id, GroupForm(
        name='owui-profiel-test', description='test', permissions={'chat': {'file_upload': True}})))


@unittest.skipUnless(HAS_APP, 'needs an Open WebUI 0.11.4 environment')
class RealApp(unittest.TestCase):
    def setUp(self):
        self.script = load_script()
        self.script.URL = ''
        self.script.transport = self.transport
        self.calls = []
        self.enterContext(mock.patch.dict(os.environ, WEBUI_ADMIN_EMAIL=EMAIL, WEBUI_ADMIN_PASSWORD=PASSWORD))

    def transport(self, method, url, headers, body):
        self.calls.append((method, url))
        response = run(client.request(method, url, headers=headers, content=body))
        return response.status_code, response.content

    def job(self):
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            code = self.script.main()
        lines = [json.loads(line) for line in out.getvalue().splitlines() if line.startswith('{"probe_run"')]
        return code, {line['probe_run']['result']: line['probe_run']['class'] for line in lines}, out.getvalue()

    def assert_clean(self):
        users = run(Users.get_users())['users']
        self.assertEqual([u.email for u in users], [EMAIL])
        from open_webui.models.chats import Chat
        from open_webui.models.files import File
        from open_webui.models.knowledge import Knowledge
        from open_webui.models.notes import Note
        from open_webui.internal.db import get_async_db_context
        from sqlalchemy import func, select

        async def count(table):
            async with get_async_db_context() as db:
                return (await db.execute(select(func.count()).select_from(table))).scalar()

        for table in (Chat, File, Knowledge, Note):
            self.assertEqual(run(count(table)), 0, table.__name__)

    def test_private(self):
        code, results, out = self.job()
        self.assertEqual(code, 0, out)
        self.assertEqual(results['total_pass'], 'pass', out)
        for name in KNOWLEDGE:
            self.assertEqual(results[name], 'pass', name)
        self.assertEqual(results['cleanup'], 'pass')
        self.assertNotIn('invalid', results.values())
        self.assertNotIn('@', out)
        self.assert_clean()

    @mock.patch.dict(os.environ, F11_SKIP='note_get,note_search')
    def test_skip_configured_note_routes(self):
        code, results, out = self.job()
        self.assertEqual(code, 0, out)
        self.assertEqual(results['cleanup'], 'pass')
        self.assertEqual(results['total_partial'], 'pass', out)
        self.assertNotIn('total_pass', results, out)
        self.assertEqual(results['note_get'], 'skip')
        self.assertEqual(results['note_search'], 'skip')
        for method, url in self.calls:
            if method == 'GET' and url.startswith('/api/v1/notes/'):
                self.assertEqual(url, '/api/v1/notes/')
        measured = {row[0] for row in self.script.checks(MADE, 'marker', 'f.txt')} - {'note_get', 'note_search'}
        for name in measured | {'chat_admin_list', 'chat_export'}:
            self.assertEqual(results[name], 'pass', out)
        self.assert_clean()

    def test_detects_an_open_route(self):
        with mock.patch.object(files_router, 'ENABLE_ADMIN_FILE_ACCESS', True):
            code, results, out = self.job()
        self.assertEqual(code, 1, out)
        self.assertEqual(results['file_get'], 'open', out)
        self.assertEqual(results['cleanup'], 'pass')
        self.assert_clean()

    def test_admin_file_access_on(self):
        for module in (knowledge, groups, retrieval_utils):
            self.enterContext(mock.patch.object(module, 'ENABLE_ADMIN_FILE_ACCESS', True))
        code, results, out = self.job()
        self.assertEqual(code, 1, out)
        for name in KNOWLEDGE:
            # Cross-base file search always enforces the grants, even with admin file access on.
            self.assertEqual(results[name], 'pass' if name == 'knowledge_file_search' else 'open', name)
        self.assertEqual(results['total_fail'], 'invalid')
        self.assertEqual(results['cleanup'], 'pass')
        self.assert_clean()

    def test_file_search_detects_either_field(self):
        # A partial result is a leak for admin and a failed positive control for the owner.
        def partial_search(method, url, headers, body):
            nonlocal answer
            status, raw = self.transport(method, url, headers, body)
            if url.startswith('/api/v1/knowledge/search/files?'):
                if answer is not None:
                    return 200, answer
                data = json.loads(raw)
                data['items'][0]['collection'][field] = ''
                answer = json.dumps(data).encode()
                if owner:
                    return 200, answer
            return status, raw

        self.script.transport = partial_search
        for field, owner in (('name', False), ('description', False), ('description', True)):
            with self.subTest(masked=field, owner=owner):
                answer = None
                code, results, out = self.job()
                self.assertEqual(code, 2 if owner else 1, out)
                self.assertEqual(results['knowledge_file_search'], 'invalid' if owner else 'open')
                self.assertEqual(results['cleanup'], 'pass')
                self.assert_clean()

    def test_cleans_up_after_a_failure(self):
        with mock.patch.object(self.script, 'checks', side_effect=RuntimeError('synthetic')):
            code, results, out = self.job()
        self.assertEqual(code, 2, out)
        self.assertEqual(results['cleanup'], 'pass', out)
        self.assertNotIn('Traceback', out)
        self.assert_clean()

    def test_cleans_up_when_an_answer_is_lost(self):
        real = self.transport

        def lose_note(method, url, headers, body):
            answer = real(method, url, headers, body)
            if url.endswith('/api/v1/notes/create'):
                raise OSError('synthetic: made on the server, answer lost')
            return answer

        self.script.transport = lose_note
        code, results, out = self.job()
        self.assertEqual(code, 2, out)
        self.assertEqual(results['cleanup'], 'pass', out)
        self.assert_clean()

    def test_knowledge_creation_errors(self):
        for status, result in ((401, 'knowledge'), (403, 'knowledge'), (500, 'run')):
            with self.subTest(status=status):
                self.script.transport = lambda method, url, headers, body: (
                    (status, b'{}') if url.endswith('/api/v1/knowledge/create')
                    else self.transport(method, url, headers, body))
                actual, results, out = self.job()
                self.assertEqual(actual, 2, out)
                self.assertEqual(results[result], 'invalid', out)
                self.assertEqual(results['total_fail'], 'invalid', out)
                self.assertEqual(results['cleanup'], 'pass', out)
                self.assert_clean()

    def test_removes_what_a_killed_run_left(self):
        admin = self.script.signin()
        made = {}
        owner = self.script.create_user(admin, made)
        self.script.create_data(owner, made, 'oldmarker', 'f11-proef-old.txt')
        code, results, out = self.job()
        self.assertEqual(results['cleanup'], 'pass', out)
        self.assert_clean()


if __name__ == '__main__':
    try:
        unittest.main()
    finally:
        if HAS_APP:
            run(client.aclose())
            while pending := asyncio.all_tasks(loop):
                run(asyncio.wait(pending, timeout=5))
                break
            loop.close()
            shutil.rmtree(TMP, ignore_errors=True)
