"""A real dispatched worker's question is answered in Linear and the same task continues.

Only the provider HTTP and model decisions are fixtures. No live account or user
answer is fabricated: the disposable provider supplies a clearly scoped test reply.

HF-917: a delegation runs no Linear conversation, so a worker has no conversation to
``clarify`` into. It blocks with its question; the bridge shows it in the Agent Session
("Waiting on you"); the person's reply there becomes a native comment on the task and
resumes it, and the next run reads the reply. A Stop is never undone by a reply.
"""
import asyncio
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import os
from pathlib import Path
import threading
import subprocess
import sys

from types import MethodType
import unittest
from unittest.mock import patch

if os.environ.get("HERMES_AGENT_SRC"):
    sys.path.insert(0, os.environ["HERMES_AGENT_SRC"])

REPLY = "Blue, please (palette-reply-7)."
REPLY_TOKEN = "palette-reply-7"  # only the person's reply carries it, so a run that read the reply is visible


@unittest.skipUnless(os.environ.get('HERMES_AGENT_SRC'), 'requires explicit native source')
class WorkerQuestions(unittest.IsolatedAsyncioTestCase):
    async def test_real_worker_question_is_answered_in_linear_and_the_same_task_continues(self):
        await self.isolated_flow(False)

    async def test_a_reply_after_stop_keeps_a_real_worker_question_stopped(self):
        await self.isolated_flow(True)

    async def isolated_flow(self, stop):
        if os.environ.get("HERMES_WORKER_QUESTION_CHILD"):
            return await self.flow(stop=stop)
        environment = {key: os.environ[key] for key in (
            "PATH", "LANG", "TZ", "HOME", "HERMES_HOME", "HERMES_RUNTIME_DIR",
            "XDG_CONFIG_HOME", "XDG_CACHE_HOME", "PYTHONDONTWRITEBYTECODE", "HERMES_AGENT_SRC",
        ) if key in os.environ}
        environment["HERMES_WORKER_QUESTION_CHILD"] = "stop" if stop else "complete"
        name = ("test_a_reply_after_stop_keeps_a_real_worker_question_stopped" if stop else
                "test_real_worker_question_is_answered_in_linear_and_the_same_task_continues")
        result = await asyncio.to_thread(subprocess.run, [sys.executable, str(Path(__file__).resolve()),
            "WorkerQuestions." + name], env=environment, capture_output=True, text=True, timeout=150)
        self.assertEqual(result.returncode, 0, result.stdout[-4000:] + result.stderr[-6000:])

    async def flow(self, stop=False):
        from test_linear_native_input_seam import NativeInputSeamScenarios
        fixture = NativeInputSeamScenarios()
        await fixture.asyncSetUp()
        worker_env = patch.dict(os.environ, PYTHONPATH=os.environ["HERMES_AGENT_SRC"])
        worker_env.start()
        self.addCleanup(worker_env.stop)
        self.addCleanup(fixture.doCleanups)
        self.addAsyncCleanup(fixture.asyncTearDown)
        from hermes_cli import kanban_db as kb
        from hermes_cli.kanban_db_workspace import resolve_workspace, set_workspace_path
        from gateway.session_contract import SessionActor, Submission
        from gateway.session_authority import SessionAuthority
        from gateway.session_kanban import build_kanban_policy
        from gateway.session_local import create_local_session

        requests = []
        class Model(BaseHTTPRequestHandler):
            def log_message(self, *_args):
                pass
            def do_POST(self):
                body = json.loads(self.rfile.read(int(self.headers['Content-Length'])))
                requests.append(body)
                messages = body.get('messages') or []
                tools = {item['function']['name'] for item in body.get('tools', [])}
                acted = any(item.get('role') == 'tool' for item in messages)
                message, finish = {'role': 'assistant', 'content': 'Verified bounded result.'}, 'stop'
                if tools and not acted:
                    # The worker's task context carries the reply as a native comment once a person answered.
                    name, args = (('kanban_complete', {'summary': 'Confirmed Blue from the reply; no files or settings changed.'})
                                  if REPLY_TOKEN in json.dumps(messages) else
                                  ('kanban_block', {'reason': 'Choose Blue or Green for the palette.', 'kind': 'needs_input'}))
                    assert name in tools, (name, tools)
                    message = {'role': 'assistant', 'content': None, 'tool_calls': [{'index': 0,
                        'id': 'choice-' + str(len(requests)), 'type': 'function',
                        'function': {'name': name, 'arguments': json.dumps(args)}}]}
                    finish = 'tool_calls'
                payload = json.dumps({'id': 'worker-choice', 'choices': [{'index': 0, 'message': message,
                    'finish_reason': finish}], 'usage': {'prompt_tokens': 10, 'completion_tokens': 5, 'total_tokens': 15}}).encode()
                kind = 'application/json'
                if body.get('stream'):
                    payload = ('data: ' + json.dumps({'id': 'worker-choice', 'choices': [{'index': 0,
                        'delta': message, 'finish_reason': finish}]}) + '\n\ndata: [DONE]\n\n').encode()
                    kind = 'text/event-stream'
                self.send_response(200)
                self.send_header('Content-Type', kind)
                self.send_header('Content-Length', str(len(payload)))
                self.end_headers()
                self.wfile.write(payload)
        peer = ThreadingHTTPServer(('127.0.0.1', 0), Model)
        threading.Thread(target=peer.serve_forever, daemon=True).start()
        self.addCleanup(peer.server_close)
        self.addCleanup(peer.shutdown)
        cfg = {'gateway': {'multiplex_profiles': False},
               'model': {'default': 'loop-model', 'provider': 'custom', 'api_key': 'loopback-only',
                         'base_url': f'http://127.0.0.1:{peer.server_port}/v1'},
               'platform_toolsets': {'cli': ['file', 'kanban', 'terminal']},
               'auxiliary': {'title_generation': {'enabled': False}},
               'agent': {'max_turns': 8, 'api_max_retries': 0, 'clarify_timeout': 20},
               'approvals': {'single_query_mode': 'deny'}, 'terminal': {'backend': 'local'}}
        (fixture.home / 'config.yaml').write_text(json.dumps(cfg))
        fixture.adapter.set_authorization_check(lambda actor, *_a, **_k: actor == fixture.USER)

        def linear_inputs():
            """Admitted Linear conversation inputs; a worker's own local session is not one."""
            return [row for row in fixture.rows() if row['payload'].get('native_text_v1')]
        await fixture.deliver('delegated-choice', 'Use clarify to choose Blue or Green, then confirm.', action='created')
        await fixture.until(lambda: fixture.inbox_row('delegated-choice')[2] == 'imported')
        self.assertEqual(linear_inputs(), [])  # the delegation started the work with no conversation beside it
        task_id = fixture.bridge.store.get(fixture.ISSUE)['task_id']
        self.assertEqual(fixture.board.get(task_id).status, 'ready')

        actor = SessionActor('owner', str(fixture.home), frozenset({'session:create', 'session:submit'}), 'test-owner')
        connection = type('Connection', (), {'authority': fixture.authority, 'actor': actor, 'native_owner': True})()
        # Use the ordinary authenticated runtime endpoints for worker adoption;
        # persistence never falls back to a fixture connection or direct writes.
        from gateway.control_socket import GatewayControlServer, build_identify_payload
        from gateway.runtime_bootstrap import TicketStore
        from gateway.run_api import start_gateway_api, stop_gateway_api
        fixture.runner.session_ticket_store = TicketStore(fixture.authority.instance_id, frozenset({str(fixture.home)}))
        descriptor = {**build_identify_payload(), 'instance_id': fixture.authority.instance_id,
            'runtime_protocol': 1, 'authority_epoch': fixture.authority.epoch, 'state': 'starting',
            'supervisor': 'none', 'capabilities': ['session-authority-v1', 'durable-admission-v1'],
            'served_profiles': [{'profile_id': str(fixture.home), 'home': str(fixture.home)}]}
        fixture.runner.session_runtime_descriptor = descriptor
        server = GatewayControlServer(fixture.home, verb_handlers={'identify': lambda: descriptor})
        server.ticket_store = fixture.runner.session_ticket_store
        self.assertTrue(await server.start())
        self.addAsyncCleanup(server.stop)
        api = await start_gateway_api(fixture.runner)
        self.addAsyncCleanup(stop_gateway_api, api)
        descriptor.update(state='ready', api_origin=api.api_origin)
        fixture.authority._schedule = MethodType(SessionAuthority._schedule, fixture.authority)

        from hermes_fleet_linear_plugin.api import LinearError

        def board_status():
            """The task's status, or None while a live native connection briefly locks the board.

            The bridge reports that lock as a retryable read and retries it on its next pass; this
            wait does the same. Any other read failure still fails the test."""
            try:
                return fixture.board.get(task_id).status
            except LinearError as exc:
                if exc.retryable:
                    return None
                raise

        async def run_worker(request_id, until_status):
            """The dispatcher's claim and a real managed worker run, until the task reaches ``until_status``."""
            with fixture.board.conn() as conn:
                task = kb.claim_task(conn, task_id)
                self.assertIsNotNone(task)
                set_workspace_path(conn, task_id, resolve_workspace(task, board=fixture.board.board))
                task = kb.get_task(conn, task_id)
            params = {'board': fixture.board.board or 'default', 'task_id': task.id,
                      'run_id': task.current_run_id, 'claim_lock': task.claim_lock}
            policy, secrets = build_kanban_policy(connection, params, cfg)
            # No Linear conversation exists for this work, so the worker gets no clarify consumer.
            self.assertNotIn('prompt_consumer_admission_id', json.loads(policy.kanban_json))
            ref = create_local_session(fixture.authority, actor, {'request_id': request_id},
                                       trusted_policy=policy, trusted_secrets=secrets)
            await fixture.authority.submit(actor, Submission(request_id, ref,
                {'text': f'work kanban task {task.id}', 'finite': True}, 'queue'))
            try:
                await fixture.until(lambda: board_status() == until_status)
                await fixture.until(lambda: ref.session_id not in getattr(fixture.authority, '_managed_workers', {}))
            except BaseException:
                print("MODEL_REQUEST_COUNT", len(requests))
                for log in fixture.home.glob("**/*.log"):
                    print("WORKER_LOG", log.name, log.read_text()[-12000:])
                raise
            return task

        first = await run_worker('first-worker-run', 'blocked')
        worker_requests = [body for body in requests if body.get('tools')]
        self.assertTrue(worker_requests)
        for body in worker_requests:
            system_prompt = '\n'.join(
                item['content'] if isinstance(item['content'], str) else
                '\n'.join(block['text'] for block in item['content'] if block.get('type') == 'text')
                for item in body['messages'] if item.get('role') in ('system', 'developer'))
            self.assertIn('Kanban task execution protocol', system_prompt)
            # The worker asks by blocking: no live conversation is offered to clarify into.
            self.assertIn('Block on genuine ambiguity', system_prompt)
            self.assertNotIn('trusted human conversation for `clarify`', system_prompt)
        # The bridge shows the worker's question in the Agent Session, with what the person does next.
        for _ in range(2):
            await asyncio.to_thread(fixture.bridge.pump_kanban)
            await asyncio.to_thread(fixture.bridge.flush)
        questions = [item['content']['body'] for item in fixture.provider.activities.values()
                     if item.get('content', {}).get('type') == 'elicitation']
        self.assertEqual(len(questions), 1, questions)
        self.assertIn('Choose Blue or Green for the palette', questions[0])
        self.assertIn('reply here', questions[0])

        if stop:
            await fixture.deliver('stop-worker-choice', 'Stop', signal='stop')
            await fixture.until(lambda: fixture.inbox_row('stop-worker-choice')[2] == 'imported')
            await fixture.deliver('late-blue-reply', REPLY)
            await fixture.until(lambda: fixture.inbox_row('late-blue-reply')[2] == 'imported')
            self.assertEqual(fixture.board.get(task_id).status, 'blocked')  # a reply never undoes a Stop
            with fixture.board.read_conn() as conn:
                self.assertIn(REPLY, [comment.body for comment in fixture.board.comments(conn, task_id)])
                self.assertEqual(kb.latest_run(conn, task_id).id, first.current_run_id)
            self.assertEqual(linear_inputs(), [])
            return

        await fixture.deliver('blue-reply', REPLY)
        await fixture.until(lambda: fixture.inbox_row('blue-reply')[2] == 'imported')
        self.assertEqual(fixture.board.get(task_id).status, 'ready')  # the reply resumed the same task
        self.assertEqual(linear_inputs(), [])  # and ran no Linear conversation turn
        second = await run_worker('second-worker-run', 'done')
        self.assertNotEqual(first.current_run_id, second.current_run_id)
        with fixture.board.read_conn() as conn:
            self.assertEqual(kb.latest_run(conn, task_id).id, second.current_run_id)
            tasks = [row[0] for row in conn.execute("SELECT id FROM tasks")]
        self.assertEqual(tasks, [task_id])
        self.assertTrue(any(REPLY_TOKEN in json.dumps(body.get('messages')) for body in requests))
        self.assertFalse(any(event.kind == 'block_loop_detected' for event in fixture.board.history(task_id, 0)))
        for _ in range(2):
            await asyncio.to_thread(fixture.bridge.pump_kanban)
            await asyncio.to_thread(fixture.bridge.flush)
        responses = [item for item in fixture.provider.activities.values()
                     if item.get('content', {}).get('type') == 'response']
        self.assertEqual(len(responses), 1)
        comments = list(fixture.provider.comment_records.values())
        self.assertEqual(len(comments), 1)
        comment = comments[0]
        self.assertIsNone(comment['parent'])
        self.assertEqual(comment['user']['id'], fixture.provider.viewer)
        self.assertEqual(comment['issue']['id'], fixture.ISSUE)
        self.assertIn('Blue', comment['body'])
        self.assertTrue(await asyncio.to_thread(fixture.bridge.api.verify_completion_comment,
            comment['id'], fixture.ISSUE, comment['body']))
        pointer = fixture.bridge.store.outbox_row(responses[0]['id'])['payload']
        self.assertTrue(pointer['native_outcome_pointer'])
        self.assertEqual(pointer['requires_comment_id'], comment['id'])
        self.assertNotIn('Blue', responses[0]['content']['body'])
        self.assertEqual(responses[0]['content']['body'],
            'Completed. The result and checks are in the issue comment.')
        self.assertEqual(linear_inputs(), [])


if __name__ == "__main__":
    unittest.main()
