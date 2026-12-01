"""Completion semantics regressions without invoking a vendor or model."""
import importlib.machinery
import importlib.util
import sys
import unittest
from support import packaged_root

sys.path.insert(0, str(packaged_root() / 'bin'))
from plugin_runtime import Job

loader = importlib.machinery.SourceFileLoader(
    'completion_adapter', str(packaged_root() / 'bin/cursor-mcp-adapter'))
spec = importlib.util.spec_from_loader(loader.name, loader)
adapter = importlib.util.module_from_spec(spec)
loader.exec_module(adapter)


class CompletionTests(unittest.TestCase):
    def test_reserved_prompt_does_not_erase_a_pending_cancellation(self):
        session = adapter.Session('local-handle', '/unused', 'reject-once')
        session.vendor_id = 'native-session'
        session.busy = True
        session.cancelled.set()
        def request(*args):
            self.assertTrue(session.cancelled.is_set())
            return {'stopReason': 'cancelled', 'cancelled': True}
        session.request = request
        self.assertTrue(session.prompt({'prompt': 'not-executed'}, Job(), reserved=True)['is_error'])
if __name__ == '__main__':
    unittest.main()
