"""Exercise malformed requests on the shipped stdio entrypoint."""

import tempfile
import unittest

from support import Client


class RobustnessTests(unittest.TestCase):
    def setUp(self):
        directory = self.enterContext(tempfile.TemporaryDirectory())
        self.client = Client(directory, protocol='9999-01-01')
        self.addCleanup(self.client.close)

    def test_unknown_arguments_are_rejected(self):
        response = self.client.call('cursor.acp.prompt', {
            'prompt': 'hello', 'arbitrary_cwd': '/outside',
        })
        self.assertTrue(response.get('error') or response['result']['isError'])

    def test_unimplemented_protocol_is_not_echoed_and_connection_works(self):
        self.assertEqual(self.client.initialization['result']['protocolVersion'], '2025-06-18')
        self.assertEqual(self.client.request('ping')['result'], {})

    def test_non_object_request_has_protocol_error(self):
        self.client.send([])
        self.assertEqual(self.client.receive()['error']['code'], -32600)


if __name__ == '__main__':
    unittest.main()
