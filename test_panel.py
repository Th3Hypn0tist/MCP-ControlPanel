"""Run: python3 -m unittest -v test_panel.py"""
import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import panel


class ControlPanelTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.file = self.root / 'server.py'
        self.file.write_text('import sys,time\nfrom http.server import HTTPServer,BaseHTTPRequestHandler\np=int(sys.argv[-1])\nHTTPServer(("127.0.0.1",p),BaseHTTPRequestHandler).serve_forever()\n')
        self.registry = {'version': 1, 'services': []}
        p = patch.object(panel, 'base_dir', return_value=self.root)
        p.start()
        self.addCleanup(p.stop)

    def test_registration_and_no_delete_source(self):
        with patch.object(panel, 'endpoint_alive', return_value=False):
            service = panel.add_service(self.registry, str(self.file), 9999)
            self.assertEqual(service['port'], 9999)
            self.assertEqual(panel.suggest_port(self.registry), 9998)
            panel.delete_service(service, self.registry)
        self.assertTrue(self.file.exists())
        self.assertEqual(self.registry['services'], [])

    def test_duplicate_port(self):
        with patch.object(panel, 'endpoint_alive', return_value=False):
            panel.add_service(self.registry, str(self.file), 9999)
            with self.assertRaises(ValueError):
                panel.add_service(self.registry, str(self.file), 9999)

    def test_process_fingerprint_prevents_unmanaged_stop(self):
        with patch.object(panel, 'endpoint_alive', return_value=True):
            service = {'name': 'x', 'file': str(self.file), 'port': 9999, 'pid': os.getpid(), 'starttime': 'wrong'}
            self.assertEqual(panel.status(service), 'PORT BUSY')
            with self.assertRaises(ValueError):
                panel.stop_service(service, self.registry)

    def test_registry_roundtrip(self):
        with patch.object(panel, 'endpoint_alive', return_value=False):
            panel.add_service(self.registry, str(self.file), 9999, ['workspace'])
        self.assertEqual(panel.load_registry(), self.registry)


if __name__ == '__main__':
    unittest.main()
