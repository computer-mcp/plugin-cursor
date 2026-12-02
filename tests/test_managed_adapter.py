"""Exercise the packaged Cursor adapter on its private carrier and ordinary MCP."""

import base64
import json
import os
from pathlib import Path
import select
import socket
import subprocess
import sys
import tempfile
import threading
import time
import unittest
import uuid

from support import Client, PEER, ROOT, clean_environment, packaged_root, smoke_call

CAPABILITY = 'io.github.computer-mcp/vendor-execution-v1'
METADATA = 'io.github.computer-mcp/work-invocation'
START_TRANSPORT = ROOT / 'tests/Fixtures/vendor_start_transport.py'
REFUSAL = 'vendor_effect_denied'


class VendorFixture:
    """Drive the adapter contract with a local socket and a deterministic ACP peer."""

    def __init__(self, home, answer_error, vendor_env=None, *, settle_workload=True):
        self.socket, self.adapter_socket = socket.socketpair()
        self.home = home
        self.answer_error = answer_error
        self.vendor_env = {**clean_environment(home), 'CURSOR_SOURCE_FIXTURE': '1',
                           **(vendor_env or {})}
        self.settle_workload = settle_workload
        self.thread = threading.Thread(target=self.serve, daemon=True)
        self.vendor = None
        self.turn = None
        self.stop_requested = False
        self.stop_sent = False
        self.stop_call = None
        self.cancel_writes = []
        self.hold_stop_output = self.vendor_env.get('FIXTURE_COMPLETION_PERMISSION') == '1'
        self.answers = []
        self.retirements = 0
        self.launches = 0
        self.error = None
        self.thread.start()

    def serve(self):
        try:
            with self.socket.makefile('rb') as incoming:
                for line in incoming:
                    request = json.loads(line)
                    result = self.respond(request)
                    self.socket.sendall(json.dumps({'id': request['id'], **result}).encode() + b'\n')
        except (BrokenPipeError, ConnectionResetError):
            pass
        except Exception as error:
            self.error = error
            self.socket.shutdown(socket.SHUT_RDWR)
        finally:
            self.retire()
            self.socket.close()

    def respond(self, request):
        op = request['op']
        result = {}
        if op == 'initialize':
            result = {'capability': request['capability']}
        elif op == 'bind':
            result = {'probe': 'probe', 'workload': 'workload'}
        elif op == 'probe':
            completed = subprocess.run(
                [sys.executable, str(PEER), '--version'], env=clean_environment(self.home),
                capture_output=True, timeout=3, check=True)
            assert completed.stdout == b'2026.05.04-08e5280\n', completed
        elif op == 'launch':
            assert self.vendor is None
            self.launches += 1
            self.vendor = subprocess.Popen(
                [sys.executable, str(PEER), 'acp'], cwd=self.home,
                env=self.vendor_env,
                stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
        elif op == 'read':
            if self.vendor is None:
                return {'error': 'vendor_effect_stale'}
            if self.hold_stop_output and self.stop_requested:
                # The adapter must drain the pending answer before it can read the terminal reply.
                return {'result': {'eof': False}}
            if select.select([self.vendor.stdout], [], [], .02)[0]:
                data = os.read(self.vendor.stdout.fileno(), 65536)
                result = ({'data': base64.b64encode(data).decode(), 'cursor': request['after'] + 1}
                          if data else {'eof': True})
            else:
                result = {'eof': False}
        elif op == 'write':
            message = json.loads(request['data'])
            kind = request['kind']
            if kind == 'prompt':
                self.turn = request['call']
                self.stop_requested = self.stop_sent = False
            if kind == 'cancel':
                self.cancel_writes.append(request['call'])
                if not self.stop_requested or self.stop_sent or self.turn is None:
                    return {'error': 'vendor_effect_stale'}
                self.stop_sent = True
            if kind == 'answer' and self.answer_error == REFUSAL:
                return {'error': REFUSAL}
            if kind in ('answer', 'housekeeping'):
                self.answers.append(message)
            if kind == 'housekeeping':
                self.hold_stop_output = False
            self.vendor.stdin.write(request['data'].encode() + b'\n')
            self.vendor.stdin.flush()
            if kind == 'answer' and self.answer_error:
                return {'error': self.answer_error}
        elif op == 'stop':
            if self.turn is not None:
                # The carrier records the request. The adapter sends the ACP cancel frame.
                self.stop_requested = True
                self.stop_call = request['call']
                result = {'turn': self.turn, 'dispatched': True, 'sent': self.stop_sent}
        elif op == 'finish' and request['call'] == self.turn:
            self.turn = None
        elif op == 'receipt':
            result = {'retired': self.vendor is None, 'probe': 'probe', 'workload': 'workload'}
        elif op == 'retire':
            self.retire()
            self.retirements += 1
            result = {'retired': True, 'probe_settled': True,
                      'workload_settled': self.settle_workload}
        else:
            assert op in ('ready', 'pending', 'finish', 'detach'), request
        return {'result': result}

    def retire(self):
        if self.vendor is not None:
            process, self.vendor = self.vendor, None
            try:
                process.stdin.close()
                process.wait(timeout=2)
            except subprocess.TimeoutExpired:
                process.kill()
                process.wait(timeout=2)
                raise
            finally:
                process.stdout.close()
                process.stderr.close()

    def close(self):
        self.adapter_socket.close()
        self.thread.join(timeout=5)
        if self.thread.is_alive():
            self.socket.shutdown(socket.SHUT_RDWR)
            self.thread.join(timeout=5)
        if self.thread.is_alive():
            raise AssertionError('Fixture carrier did not finish')
        if self.error:
            raise self.error


class ManagedAdapterTests(unittest.TestCase):
    def setUp(self):
        self.home = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.adapter = packaged_root() / 'bin/cursor-mcp-adapter'

    def managed(self, answer_error=None, *, transport=False, vendor_env=None, settle_workload=True):
        host = VendorFixture(self.home, answer_error, vendor_env, settle_workload=settle_workload)
        self.addCleanup(host.close)
        fd = host.adapter_socket.fileno()
        bootstrap = (
            'import os,sys; fd=int(sys.argv[1]); '
            'os.dup2(fd,3); os.set_inheritable(3,True); '
            'os.close(fd) if fd!=3 else None; os.execv(sys.executable,[sys.executable,*sys.argv[2:]])'
        )
        entry = [str(START_TRANSPORT), str(self.adapter)] if transport else [str(self.adapter)]
        client = Client(self.home, {
            'COMPUTER_MCP_HOST_CONTEXT': CAPABILITY, 'COMPUTER_MCP_HOST_FD': '3',
            'HOME': str(self.home),
        }, [sys.executable, '-B', '-c', bootstrap, str(fd), *entry, '--host-vendor-execution'],
            pass_fds=(fd,))
        self.addCleanup(client.close)
        host.adapter_socket.close()
        self.assertIs(client.initialization['result']['capabilities']['experimental'][CAPABILITY], True)
        return client, host

    def raw_call(self, client, name, arguments=None, *, wait=True):
        client.serial += 1
        identifier = client.serial
        client.send({
            'jsonrpc': '2.0', 'id': identifier, 'method': 'tools/call',
            'params': {'name': 'cursor.acp.' + name, 'arguments': arguments or {},
                       '_meta': {METADATA: str(uuid.uuid4())}},
        })
        return client.wait(identifier, timeout=10) if wait else identifier

    def value(self, response):
        self.assertFalse(response['result']['isError'], response)
        return Client.value(response)

    def pending(self, client, session):
        deadline = time.monotonic() + 3
        while time.monotonic() < deadline:
            requests = self.value(self.raw_call(client, 'requests.list', {'session': session}))['requests']
            if requests:
                return requests[0]
            time.sleep(.01)
        self.fail('Peer did not request a manual answer')

    def interactive(self, client):
        session = self.value(self.raw_call(client, 'session.open', {'permission_policy': 'manual'}))['session']
        prompt = self.raw_call(client, 'session.prompt', {
            'session': session, 'prompt': 'permission-on-cancel', 'timeout_seconds': 10,
        }, wait=False)
        token = self.pending(client, session)['request_id']
        answer = {'outcome': {'outcome': 'selected', 'optionId': 'opaque-yes'}}
        response = self.raw_call(client, 'requests.respond', {
            'session': session, 'request_id': token, 'response': answer,
        })
        self.assertTrue(response['result']['isError'])
        return session, prompt, token, Client.value(response)['error']['code']

    def test_definitive_answer_refusal_leaves_turn_to_settle_pending_and_reuse_session(self):
        client, host = self.managed(REFUSAL)
        session, prompt, token, code = self.interactive(client)
        self.assertEqual(code, 'response_refused')
        self.assertEqual(self.pending(client, session)['request_id'], token)
        self.assertTrue(self.value(self.raw_call(client, 'session.cancel', {'session': session}))['cancel_requested'])
        stopped = client.wait(prompt, timeout=5)
        self.assertTrue(stopped['result']['isError'])
        self.assertEqual(Client.value(stopped)['native_result'], {'stopReason': 'cancelled'})
        self.assertEqual(host.answers, [
            {'jsonrpc': '2.0', 'id': 900, 'result': {'outcome': {'outcome': 'cancelled'}}},
        ])
        self.assertEqual(host.retirements, 0)
        self.assertEqual(self.value(self.raw_call(client, 'requests.list', {'session': session}))['requests'], [])
        reused = self.value(self.raw_call(client, 'session.prompt', {'session': session, 'prompt': 'hello'}))
        self.assertEqual(reused['text'], 'hello')
        self.assertEqual((self.home / 'cursor-native-starts.jsonl').read_text().count('\n'), 1)
        self.value(self.raw_call(client, 'session.close', {'session': session}))
        self.assertEqual(host.retirements, 1)

    def test_unknown_answer_delivery_retires_without_replaying_answer(self):
        client, host = self.managed('cleanup_unconfirmed')
        session, prompt, _, code = self.interactive(client)
        self.assertEqual(code, 'response_unknown')
        client.wait(prompt, timeout=5)
        self.assertEqual(host.answers, [
            {'jsonrpc': '2.0', 'id': 900,
             'result': {'outcome': {'outcome': 'selected', 'optionId': 'opaque-yes'}}},
        ])
        self.assertGreaterEqual(host.retirements, 1)
        result = self.raw_call(client, 'session.prompt', {'session': session, 'prompt': 'hello'})
        self.assertTrue(result['result']['isError'])

    def test_packaged_adapter_reconciles_a_dropped_launch_reply_without_replay(self):
        client, host = self.managed(None, transport=True)
        control = self.home / 'cursor-start-transport'
        (control / 'fault').write_text('lose-reply')
        opening = self.raw_call(client, 'session.open', wait=False)

        def event(name, timeout=3):
            path = control / (name + '.json')
            deadline = time.monotonic() + timeout
            while time.monotonic() < deadline:
                if path.is_file():
                    return json.loads(path.read_text())
                time.sleep(.01)
            self.fail('Fixture did not observe ' + name)

        dropped = event('launch-dropped')
        lookup = event('receipt', timeout=12)
        for field in ('call', 'acquisition', 'child'):
            self.assertEqual(dropped['request'][field], lookup['request'][field])
        self.assertFalse(lookup['reply']['result']['retired'])
        self.assertIsNone(host.vendor.poll())
        effects = self.home / 'cursor-vendor-effects.jsonl'
        self.assertEqual([(row['phase'], row['pid']) for row in map(json.loads, effects.read_text().splitlines())],
                         [('workload', host.vendor.pid)])
        (control / 'receipt.release').touch()
        retired = event('retire')
        self.assertTrue(retired['reply']['result']['retired'])
        self.assertIsNone(host.vendor)
        (control / 'retire.release').touch()
        response = client.wait(opening, timeout=5)
        self.assertTrue(response['result']['isError'])
        self.assertEqual(Client.value(response)['error']['code'], 'timeout')
        self.assertEqual((host.launches, host.retirements), (1, 1))
        self.assertFalse((control / 'launch-replayed.json').exists())
        self.assertFalse((self.home / 'cursor-native-starts.jsonl').exists())

    def test_managed_authentication_required_stops_before_session_load(self):
        client, host = self.managed(None, vendor_env={
            'FIXTURE_AUTH_ERROR_CODE': '-32000',
            'FIXTURE_AUTH_ERROR_MESSAGE': 'fixture-sensitive-message',
        })
        response = self.raw_call(client, 'session.open', {'resume_session_id': 'saved-conversation'})
        self.assertTrue(response['result']['isError'])
        self.assertEqual(Client.value(response)['error'], {
            'code': 'authentication_required',
            'message': 'Cursor sign-in required (RPC code -32000).',
        })
        self.assertNotIn('fixture-sensitive', json.dumps(response))
        self.assertFalse((self.home / 'cursor-native-starts.jsonl').exists())
        self.assertEqual(host.launches, 1)
        self.assertIsNone(host.vendor)

    def test_managed_launch_without_host_negotiation_does_not_run_vendor(self):
        environment = {**clean_environment(self.home), 'CURSOR_SOURCE_FIXTURE': '1'}
        missing = subprocess.run(
            [sys.executable, '-B', str(self.adapter), '--host-vendor-execution', '--executable', str(PEER)],
            env=environment, capture_output=True, timeout=5)
        self.assertNotEqual(missing.returncode, 0)
        self.assertIn(b'Managed Cursor requires the Host vendor channel', missing.stderr)
        self.assertFalse((self.home / 'cursor-vendor-effects.jsonl').exists())

    def test_managed_one_shot_smoke_call(self):
        call, expected = smoke_call()
        client, host = self.managed()
        result = self.value(self.raw_call(
            client, call['tool'].removeprefix('cursor.acp.'), call['arguments']))
        self.assertEqual({key: result[key] for key in expected}, expected)
        self.assertEqual((host.launches, host.retirements), (1, 1))

    def test_managed_stop_preserves_native_completion(self):
        client, host = self.managed(vendor_env={'FIXTURE_COMPLETION_PERMISSION': '1'})
        session = self.value(self.raw_call(client, 'session.open', {'permission_policy': 'manual'}))['session']
        prompt = self.raw_call(client, 'session.prompt', {
            'session': session, 'prompt': 'complete-on-cancel',
        }, wait=False)
        self.pending(client, session)
        self.assertTrue(self.value(self.raw_call(client, 'session.cancel', {
            'session': session,
        }))['cancel_requested'])
        result = self.value(client.wait(prompt, timeout=5))
        self.assertEqual(result['native_result'], {
            'stopReason': 'end_turn', 'usage': {'tokens': 7}, '_meta': {'fixture': 'completed'},
        })
        self.assertEqual(host.answers, [
            {'jsonrpc': '2.0', 'id': 900, 'result': {'outcome': {'outcome': 'cancelled'}}},
        ])
        self.assertEqual((host.launches, host.retirements), (1, 0))
        self.value(self.raw_call(client, 'session.close', {'session': session}))
        effects = self.home / 'cursor-vendor-effects.jsonl'
        turn = [row for row in map(json.loads, effects.read_text().splitlines())
                if row['phase'] in ('prompt', 'cancel', 'terminal')]
        self.assertEqual([row['phase'] for row in turn], ['prompt', 'cancel', 'terminal'])
        self.assertIsNotNone(host.stop_call)
        self.assertEqual(host.cancel_writes, [host.stop_call])
        self.assertEqual(len({(row['pid'], row['acp_id']) for row in turn}), 1)

    def test_managed_close_requires_both_child_receipts(self):
        client, _ = self.managed(settle_workload=False)
        session = self.value(self.raw_call(client, 'session.open'))['session']
        response = self.raw_call(client, 'session.close', {'session': session})
        self.assertTrue(response['result']['isError'])
        self.assertEqual(Client.value(response)['error']['code'], 'cleanup_unconfirmed')
        evidence = client.request('resources/read', {'uri': 'computer-mcp://runtime/work/v1'})
        [resource] = json.loads(evidence['result']['contents'][0]['text'])['resources']
        self.assertEqual((resource['id'], resource['state']), (session, 'uncertain'))
