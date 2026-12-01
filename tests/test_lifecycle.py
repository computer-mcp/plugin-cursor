"""Own-process cleanup tests, including abrupt adapter loss and exited leaders."""
import importlib.util
import json
import os
from pathlib import Path
import signal
import subprocess
import sys
import tempfile
import time
import unittest
from support import Client, ROOT, packaged_root, wait_file, wait_stopped

sys.path.insert(0, str(packaged_root() / 'bin'))
from plugin_runtime import EventBuffer


class LifecycleTests(unittest.TestCase):
    def scenario(self,termination):
        with tempfile.TemporaryDirectory() as temp:
            marker=Path(temp)/'pids.json'
            client=Client(temp,{'FIXTURE_MARKER':str(marker)})
            try:
                client.begin('cursor.acp.prompt',{'prompt':'fork','timeout_seconds':30})
                pids=wait_file(marker)
                if termination=='eof':client.process.stdin.close()
                else:os.kill(client.process.pid,termination)
                client.process.wait(timeout=6)
                wait_stopped(pids)
            finally:client.close()
    def test_eof_retires_vendor_and_descendant(self):self.scenario('eof')
    def test_sigterm_retires_vendor_and_descendant(self):self.scenario(signal.SIGTERM)
    def test_sigkill_parent_loss_is_detected_by_supervisor(self):self.scenario(signal.SIGKILL)
    def test_host_context_is_not_forwarded_to_vendor(self):
        with tempfile.TemporaryDirectory() as temp:
            working_directory = Path(temp, 'project').resolve()
            home = Path(temp, 'home').resolve()
            working_directory.mkdir()
            home.mkdir()
            client=Client(working_directory, {
                'COMPUTER_MCP_TEST_PRIVATE': 'must-not-inherit', 'HOME': str(home),
                'CURSOR_SOURCE_FIXTURE': '1',
            })
            try:
                response=client.call('cursor.acp.prompt',{'prompt':'env'})
                value=Client.value(response)
                self.assertFalse(response['result']['isError'],value)
                self.assertEqual(value['text'],'[]')
                [launch] = (home / 'cursor-native-starts.jsonl').read_text().splitlines()
                self.assertEqual(json.loads(launch)['cwd'], str(working_directory))
            finally:client.close()
    def test_version_mismatch_prevents_execution(self):
        with tempfile.TemporaryDirectory() as temp:
            client=Client(temp,{'FIXTURE_WRONG_VERSION':'1'})
            try:
                response=client.call('cursor.acp.prompt',{'prompt':'hello'})
                self.assertEqual(Client.value(response)['error']['code'],'incompatible_vendor')
            finally:client.close()
    def test_acp_initialization_probe_uses_native_assertion(self):
        with tempfile.TemporaryDirectory() as temp:
            report=Path(temp)/'probe.json'
            result=subprocess.run([sys.executable,str(ROOT/'scripts/probe_acp.py'),
                                   '--executable',str(ROOT/'tests/Fixtures/vendor.py'),
                                   '--output',str(report)],capture_output=True,text=True,timeout=10)
            self.assertEqual(result.returncode,0,result.stderr)
            evidence=json.loads(report.read_text())
            self.assertEqual(evidence['status'],'passed')
            self.assertEqual(evidence['response']['result']['protocolVersion'],1)
            self.assertEqual(evidence['cleanup'],'confirmed')
    def test_event_buffer_reports_exact_retention_and_small_pages(self):
        events=EventBuffer(max_events=3,max_bytes=1024)
        for i in range(3):events.append({'index':i})
        first=events.page()
        self.assertFalse(first['has_more']);self.assertFalse(first['missed_events'])
        events.append({'index':3})
        self.assertTrue(events.page()['missed_events'])
        events.append({'text':'x'*2048})
        last=events.page(4)
        self.assertTrue(last['events'][0]['event']['omitted'])
        self.assertLessEqual(events.bytes,1024)

if __name__=='__main__':unittest.main()
