"""The actual project dashboard shows snapshots and launches only explicit actions."""

import contextlib
import importlib.machinery
import importlib.util
import io
import json
import os
import subprocess
import sys
import tempfile
import threading
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from unittest.mock import patch

REPO = Path(__file__).resolve().parents[1]
MODULE = REPO / 'modules/dev/tools/projects/files/usr/local'
LIB = MODULE / 'lib/project-tools'


def load(name, path):
    """Import a helper without writing bytecode; the CLI imports project_ai by name."""
    loader = importlib.machinery.SourceFileLoader(name, str(path))
    module = importlib.util.module_from_spec(
        importlib.util.spec_from_loader(name, loader)
    )
    sys.modules[name] = module
    disabled = sys.dont_write_bytecode
    sys.dont_write_bytecode = True
    try:
        loader.exec_module(module)
    finally:
        sys.dont_write_bytecode = disabled
    return module


project_ai = load('project_ai', LIB / 'project_ai.py')
project_cli = load('project_tools_cli', MODULE / 'bin/project-tools')

START = 'systemctl --user start --no-block llama-server.service'.split()
LOAD_STATE = 'systemctl --user show -p LoadState --value llama-server.service'.split()
IS_ACTIVE = (
    'systemctl --user is-active llama-server.service llama-server-proxy.socket'.split()
)


def model(name, tags, status='unloaded', context_length=32768, source='preset'):
    return dict(
        id=name,
        source=source,
        tags=tags,
        status=dict(value=status),
        context_length=context_length,
    )


ROWS = [
    model('Qwen3.5-4b', ['chat', 'tools', 'vision', 'reasoning'], 'loaded'),
    model('gemma-4-12b', ['chat', 'tools', 'vision'], 'sleeping'),
    model('mistral-small', ['chat']),
    # Presets without downloaded files cannot serve Pi yet.
    model('spark-x2.6-4b', ['chat', 'reasoning'], context_length=None),
    model('fetching', ['chat'], 'downloading'),
    model('partial', ['chat'], 'incomplete'),
    model('kokoro', ['speech'], context_length=512),
    model('owner/Other-GGUF:Q4_K_M', ['chat'], source='cache'),
]
CHAT = ['gemma-4-12b', 'mistral-small', 'Qwen3.5-4b']


class RouterHandler(BaseHTTPRequestHandler):
    def do_GET(self):
        server = self.server
        server.requests.append((self.path, self.headers.get('Authorization')))
        if server.replies:
            status, body = server.replies.pop(0)
        else:
            status, body = 200, json.dumps(dict(object='list', data=server.rows))
        data = body.encode()
        self.send_response(status)
        self.send_header('Content-Type', 'application/json')
        self.send_header('Content-Length', str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def log_message(self, *_):
        pass


class Router(ThreadingHTTPServer):
    """A loopback router fixture that refuses connections until it listens."""

    def __init__(self):
        super().__init__(('127.0.0.1', 0), RouterHandler, bind_and_activate=False)
        self.server_bind()
        self.rows = ROWS
        self.replies = []
        self.requests = []
        self.serving = False

    def listen(self):
        self.server_activate()
        self.serving = True
        threading.Thread(target=self.serve_forever, daemon=True).start()

    def close(self):
        if self.serving:
            self.shutdown()
        self.server_close()


class ProjectAITests(unittest.TestCase):
    def setUp(self):
        folder = self.enterContext(tempfile.TemporaryDirectory())
        self.enterContext(patch.dict(os.environ, XDG_CONFIG_HOME=folder))
        os.environ.pop('LLAMA_API_KEY', None)
        self.config = Path(folder) / 'llama/server/environment.conf'
        self.config.parent.mkdir(parents=True)
        self.project = Path(folder) / 'project'
        self.project.mkdir()
        self.router = Router()
        self.addCleanup(self.router.close)
        self.port = self.router.server_port

    def configure(self, *lines):
        self.config.write_text('\n'.join(lines) + '\n')

    def commands(
        self, load_state='loaded', start_error='', on_start=None, units='inactive'
    ):
        """Replace systemctl and Pi; return the recorded (argv, options) calls.
        Read-only unit checks go to self.checks; `units` is the router's and its
        socket's state, one word for both or two."""
        calls = []
        self.checks = []
        states = units.split() * (2 if len(units.split()) == 1 else 1)

        def run(args, **options):
            if args == IS_ACTIVE:
                self.checks.append(list(args))
                return subprocess.CompletedProcess(
                    args, 3, '\n'.join(states) + '\n', ''
                )
            calls.append((list(args), options))
            if args == LOAD_STATE:
                return subprocess.CompletedProcess(args, 0, load_state + '\n', '')
            if args == START:
                if start_error:
                    return subprocess.CompletedProcess(args, 1, '', start_error)
                if on_start:
                    on_start()
                return subprocess.CompletedProcess(args, 0, '', '')
            if args == ['pi']:
                return subprocess.CompletedProcess(args, 7)
            raise AssertionError(f'Unexpected command: {args}')

        self.enterContext(patch.object(project_ai.subprocess, 'run', run))
        return calls

    def test_environment_file_supplies_port_and_key(self):
        calls = self.commands()
        self.assertEqual(project_ai.connection(), (9931, ''))
        self.configure(
            '# LLAMA_ARG_PORT=1',
            'not an assignment',
            '=4000',
            'BAD-NAME=1',
            'LLAMA_ARG_PORT="8123"',
            "LLAMA_API_KEY='file key'",
            'LLAMA_API_KEY="unterminated',
        )
        self.assertEqual(project_ai.connection(), (8123, 'file key'))
        os.environ['LLAMA_API_KEY'] = 'session key'
        self.assertEqual(project_ai.connection(), (8123, 'session key'))
        self.configure('LLAMA_ARG_PORT=99999')
        status = project_ai.router_status()
        self.assertIsNone(status['models'])
        self.assertFalse(status['can_start'])
        self.assertIn('LLAMA_ARG_PORT', status['message'])
        self.assertEqual(calls, [])

    def test_refresh_lists_downloaded_chat_presets_without_starting(self):
        calls = self.commands()
        self.configure(f'LLAMA_ARG_PORT={self.port}', 'LLAMA_API_KEY=secret')
        self.router.listen()
        self.assertEqual(
            project_ai.router_status(),
            dict(models=CHAT, can_start=False, message=''),
        )
        self.assertEqual(self.router.requests, [('/models', 'Bearer secret')])
        self.router.rows = [row for row in ROWS if row['id'] not in CHAT]
        self.assertEqual(
            project_ai.router_status(),
            dict(models=[], can_start=False, message=project_ai.NO_MODELS),
        )
        self.assertIn('Download one', project_ai.NO_MODELS)
        self.assertEqual(calls, [])

    def test_router_errors_are_reported_without_start(self):
        calls = self.commands()
        self.configure(f'LLAMA_ARG_PORT={self.port}')
        self.router.listen()
        missing_status = model('broken', ['chat'])
        del missing_status['status']
        self.router.replies = [
            (401, '{}'),
            (200, 'not json'),
            (200, json.dumps(dict(data=[missing_status]))),
        ]
        messages = [project_ai.router_status() for _ in range(3)]
        self.assertEqual({status['can_start'] for status in messages}, {False})
        self.assertIn('rejected the API key', messages[0]['message'])
        self.assertIn('Invalid response', messages[1]['message'])
        self.assertIn('Invalid response', messages[2]['message'])
        self.assertEqual(self.router.requests, [('/models', None)] * 3)
        self.assertEqual(calls, [])

    def test_refresh_offers_start_only_for_a_loaded_user_unit(self):
        self.configure(f'LLAMA_ARG_PORT={self.port}')
        calls = self.commands()
        status = project_ai.router_status()
        self.assertEqual(status['models'], None)
        self.assertTrue(status['can_start'])
        self.assertIn('offline', status['message'])
        self.assertEqual([argv for argv, _ in calls], [LOAD_STATE])
        self.commands(load_state='not-found')
        status = project_ai.router_status()
        self.assertFalse(status['can_start'])
        self.assertIn('unavailable', status['message'])

    def test_a_router_stopped_behind_its_socket_is_never_contacted(self):
        self.configure(f'LLAMA_ARG_PORT={self.port}')
        # Listening only to catch a connection: the socket would start the unit.
        self.router.listen()
        calls = self.commands(units='inactive active')
        status = project_ai.router_status()
        self.assertEqual(status['models'], None)
        self.assertTrue(status['can_start'])
        self.assertIn('offline', status['message'])
        self.assertEqual(self.router.requests, [])
        self.assertEqual(self.checks, [IS_ACTIVE])
        self.assertEqual([argv for argv, _ in calls], [LOAD_STATE])
        # Explicit starts go through the unit, then talk to the router.
        calls = self.commands(units='inactive active')
        self.assertEqual(
            project_ai.router_status(start=True),
            dict(models=CHAT, can_start=False, message=''),
        )
        self.assertEqual([argv for argv, _ in calls], [START])

    def test_start_waits_until_the_router_answers(self):
        self.configure(f'LLAMA_ARG_PORT={self.port}')
        # The unit reports started before listening, then answers 503 once.
        self.router.replies = [(503, '{}')]
        calls = self.commands(
            on_start=lambda: threading.Timer(0.5, self.router.listen).start()
        )
        self.assertEqual(
            project_ai.router_status(start=True),
            dict(models=CHAT, can_start=False, message=''),
        )
        self.assertEqual([argv for argv, _ in calls], [START])
        self.assertEqual(self.router.requests, [('/models', None)] * 2)

    def test_failed_start_keeps_start_available(self):
        self.configure(f'LLAMA_ARG_PORT={self.port}')
        self.commands(start_error='Unit llama-server.service not found.\n')
        self.assertEqual(
            project_ai.router_status(start=True),
            dict(
                models=None,
                can_start=True,
                message='Unit llama-server.service not found.',
            ),
        )
        self.commands()
        with patch.object(project_ai, 'START_TIMEOUT', 0.5):
            status = project_ai.router_status(start=True)
        self.assertTrue(status['can_start'])
        self.assertIn('did not respond', status['message'])
        self.assertIn('journalctl --user -u llama-server.service', status['message'])

    def test_open_pi_starts_the_router_and_passes_its_url(self):
        self.configure(f'LLAMA_ARG_PORT={self.port}', 'LLAMA_API_KEY="secret"')
        calls = self.commands(on_start=self.router.listen)
        with contextlib.redirect_stdout(io.StringIO()) as output:
            self.assertEqual(project_ai.open_pi(self.project), 7)
        self.assertIn('Starting', output.getvalue())
        self.assertEqual([argv for argv, _ in calls], [START, ['pi']])
        options = calls[-1][1]
        self.assertEqual(options['cwd'], self.project)
        self.assertEqual(
            options['env']['LLAMA_BASE_URL'], f'http://127.0.0.1:{self.port}'
        )
        self.assertEqual(options['env']['LLAMA_API_KEY'], 'secret')
        self.assertEqual(
            options['env']['XDG_CONFIG_HOME'], os.environ['XDG_CONFIG_HOME']
        )

    def test_open_pi_without_a_running_router_does_not_run_pi(self):
        self.configure(f'LLAMA_ARG_PORT={self.port}')
        calls = self.commands(start_error='Failed to start llama-server.service.')
        with (
            contextlib.redirect_stdout(io.StringIO()),
            self.assertRaisesRegex(ValueError, 'Failed to start'),
        ):
            project_ai.open_pi(self.project)
        self.assertEqual([argv for argv, _ in calls], [START])

    def test_cli_pi_action_runs_plain_pi_in_the_project(self):
        self.configure(f'LLAMA_ARG_PORT={self.port}')
        self.router.listen()
        calls = self.commands()
        arguments = ['project-tools', '--action', 'pi', str(self.project)]
        with patch.object(sys, 'argv', arguments):
            self.assertEqual(project_cli.main(), 7)
        self.assertEqual([argv for argv, _ in calls], [['pi']])
        options = calls[0][1]
        self.assertEqual(options['cwd'], self.project.resolve())
        self.assertNotIn('LLAMA_API_KEY', options['env'])
        with patch.object(project_cli.subprocess, 'Popen') as popen:
            project_cli.open_terminal('pi', self.project)
        self.assertEqual(
            popen.call_args.args[0][-3:], ['--action', 'pi', str(self.project)]
        )


class ProjectDashboardTests(unittest.TestCase):
    def test_real_dialog_inspects_filters_refreshes_and_dispatches_tasks(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder) / 'Example'
            root.mkdir()
            (root / 'package.json').write_text(
                '{"name":"Cool <project>","description":"Example project", "dependencies":{"react":"*"}}'
            )
            (root / 'mise.toml').write_text("""[tools]
node="26"
[tasks.check]
description="Check the project"
run="touch MUST_NOT_RUN"
[tasks.build]
description="Build the project"
run="touch MUST_NOT_RUN"
""")
            env = dict(
                os.environ,
                QT_QPA_PLATFORM='offscreen',
                PYTHONPATH=str(LIB),
                PROJECT_TEST_ROOT=str(root),
            )
            script = """
import os, time
from pathlib import Path
from PySide6.QtCore import Qt
from PySide6.QtWidgets import QApplication, QScrollArea
from project_dashboard import ProjectDialog
from unittest.mock import patch
statuses=[]
def router_status(start):
 statuses.append(start)
 if start:
  return dict(models=['gemma-4-12b', 'Qwen3.5-4b'], can_start=False, message='')
 return dict(models=None, can_start=True, message='The llama.cpp model server is offline.')
patch('project_dashboard.router_status', router_status).start()
missing=set()
def fake_ai_bins(name):
 if name in missing:
  return None
 return '/test/'+name if name in ('llama-server', 'pi', 'opencode') else which(name)
from shutil import which
patch('project_dashboard.shutil.which', fake_ai_bins).start()
root=Path(os.environ['PROJECT_TEST_ROOT'])
app=QApplication([])
calls=[]
w=ProjectDialog(root, lambda *args, **kw: calls.append((args, kw) if kw else args))
w.show()
from PySide6.QtWidgets import QPushButton
assert not any(b.text()=='Open folder' for b in w.findChildren(QPushButton))
def wait_for(condition):
 deadline=time.monotonic()+10
 while not condition():
  app.processEvents()
  if time.monotonic()>deadline: raise AssertionError('Dashboard timed out: '+w.status.text())
  time.sleep(0.005)
wait_for(lambda:w.snapshot is not None)
assert w.name.text()=='Cool <project>'
assert w.name.textFormat()==Qt.TextFormat.PlainText
assert w.findChild(type(w.hero), 'tech_React') is not None
assert not w.git_card.isVisible() and not w.maintenance.isVisible()
assert w.mise_card.isVisible()
assert w.task_list.topLevelItemCount()==2
assert w.tool_list.topLevelItemCount()==1
# The first column and both tabs grow with the window rather than clipping at 180 px.
app.processEvents()
assert w.content.itemAt(1).layout().itemAt(0).widget() is w.mise_card
w.resize(1400,1200); app.processEvents()
assert w.task_list.height()>180
w.tabs.setCurrentIndex(1); app.processEvents()
assert w.tool_list.height()>180
assert abs(w.tool_list.height()-w.tabs.contentsRect().height())<50
w.tabs.setCurrentIndex(0)

# Refresh only reads router status; Start and Open Pi start it. Pi chooses the model.
wait_for(lambda:w.model_server_start.isVisible())
assert w.findChild(QPushButton,'startModelServer') is w.model_server_start
assert w.ai_status.objectName()=='modelServerStatus'
assert w.ai_status.text()=='llama.cpp is stopped · Open Pi starts it',w.ai_status.text()
assert w.pi_open.isEnabled()
w.model_server_start.click()
wait_for(lambda:not w.model_server_start.isVisible())
assert statuses==[False,True],statuses
assert not w.model_server_start.isVisible()
assert w.ai_status.text()=='llama.cpp · 2 chat models · choose one in Pi with /model',w.ai_status.text()
assert w.ai_status.toolTip().splitlines()[1:]==['gemma-4-12b','Qwen3.5-4b'],w.ai_status.toolTip()
w.pi_open.click()
assert calls.pop()==('pi',root),calls
w.show_model_server(dict(models=['gemma-4-12b'], can_start=False, message=''))
assert w.pi_open.isEnabled() and w.ai_status.text().startswith('llama.cpp · 1 chat model ·')
# Open Pi needs a usable chat model, Pi and llama.cpp.
w.show_model_server(dict(models=[], can_start=False, message='No chat models are downloaded.'))
assert not w.pi_open.isEnabled() and not w.ai_status.toolTip()
assert w.ai_status.text()=='No chat models are downloaded.'
missing.add('pi')
w.show_model_server(dict(models=['gemma-4-12b'], can_start=False, message=''))
assert not w.pi_open.isEnabled() and w.ai_status.text()=='Pi is unavailable.'
missing.add('llama-server')
w.probe_model_server()
assert not w.model_server_worker and statuses==[False,True],statuses
assert w.ai_status.text()=='llama.cpp is unavailable.'
assert not w.pi_open.isEnabled() and not w.model_server_start.isVisible()
missing.clear()
assert w.findChild(QPushButton, 'openOpenCode').isEnabled()
w.findChild(QPushButton, 'openOpenCode').click()
assert calls.pop()==('opencode',root)
assert not calls and not (root/'MUST_NOT_RUN').exists()
w.task_search.setText('check')
assert w.task_list.topLevelItem(0).isHidden()
assert not w.task_list.topLevelItem(1).isHidden()
w.task_list.setCurrentItem(w.task_list.topLevelItem(1))
assert w.run_button.isEnabled()
w.run_button.click()
assert calls==[('task',root,'check','mise',[])],calls
w.install.click()
assert calls[-1]==('install',root)
w.upgrade.click()
assert calls[-1]==('upgrade',root)
# Refresh sees changed declarations, without keeping project history.
(root/'mise.toml').write_text('[tools]\\npython="3.14"\\n')
old=w.snapshot
w.refresh()
wait_for(lambda:w.snapshot is not old)
assert w.task_list.topLevelItemCount()==0
assert w.tool_list.topLevelItem(0).text(0)=='python'
assert w.tabs.currentIndex()==1
(root/'mise.toml').unlink()
w.refresh()
wait_for(lambda:not w.worker)
assert not w.mise_card.isVisible()
# Other runners remain useful without any Mise configuration.
(root/'package.json').write_text('{"scripts":{"build":"echo build"}}')
(root/'Makefile').write_text('test:\\n\\t@true\\n')
w.refresh()
wait_for(lambda:not w.worker)
assert w.mise_card.isVisible() and not w.install.isVisible()
assert not w.tabs.isTabVisible(1)
assert w.task_list.topLevelItemCount()==2
w.task_search.setText('npm build')
# Search is a substring across tool/name/description.
w.task_search.setText('npm')
item=next(w.task_list.topLevelItem(i) for i in range(2) if w.task_list.topLevelItem(i).text(0)=='npm')
w.task_list.setCurrentItem(item)
w.task_arguments.setText('"space value" --watch')
w.run_button.click()
assert calls[-1]==('task',root,'build','package',['space value','--watch']),calls
# Every scanner language gets a badge, including tiny shares beyond the first seven.
w.show_languages({'partial':False,'languages':[
 {'name':'Rust','percentage':80,'bytes':800,'files':1,'color':'#dea584'},
 {'name':'Tiny','percentage':0.001,'bytes':1,'files':1,'color':'#808080'},
 {'name':'Empty','percentage':0,'bytes':0,'files':1,'color':'#808080'},
 *[{'name':'Other'+str(i),'percentage':20/9,'bytes':20,'files':1,'color':'#808080'} for i in range(9)]]})
app.processEvents()
assert w.findChild(QScrollArea).horizontalScrollBar().maximum()==0
badges={w.tech_layout.itemAt(i).widget().objectName():w.tech_layout.itemAt(i).widget() for i in range(w.tech_layout.count())}
from PySide6.QtWidgets import QLabel, QProgressBar
assert 'tech_Rust' in badges and all('tech_Other'+str(i) in badges for i in range(9))
assert badges['tech_Rust'].findChild(QLabel,'techPercentage').text()=='80.0%'
assert badges['tech_Tiny'].findChild(QLabel,'techPercentage').text()=='<0.1%'
assert 'tech_Empty' not in badges
assert not w.findChildren(QProgressBar)
w.zed='/test/zeditor'
with patch('project_dashboard.subprocess.Popen') as popen:
 w.open_editor()
 assert popen.call_args.args[0][-2:]==['/test/zeditor',str(root)]
# Refreshing Git metadata selects Fetch; clicks only dispatch an action.
import subprocess
subprocess.run(['git','init','-q','-b','main',str(root)],check=True)
subprocess.run(['git','-C',str(root),'remote','add','origin','git@example.invalid:owner/repo.git'],check=True)
subprocess.run(['git','-C',str(root),'add','package.json'],check=True)
w.refresh();wait_for(lambda:not w.worker)
assert w.sync.text()=='Fetch' and w.sync.isEnabled()
assert w.commit.isEnabled()
w.sync.click();assert calls[-1]==('fetch',root)
w.commit.click();assert calls[-1]==('commit',root)
assert not (root/'MUST_NOT_RUN').exists()
w.close()
"""
            result = subprocess.run(
                [sys.executable, '-c', script],
                check=False,
                env=env,
                capture_output=True,
                text=True,
                timeout=35,
            )
            self.assertEqual(result.returncode, 0, result.stderr + result.stdout)


if __name__ == '__main__':
    unittest.main()
