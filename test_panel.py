"""Standard-library unit and process integration tests."""
import json
import os
import socket
import subprocess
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
        self.checkout = self.root / 'source'
        self.checkout.mkdir()
        self.file = self.checkout / 'server.py'
        self.file.write_text('import sys\nfrom http.server import HTTPServer,BaseHTTPRequestHandler\n'
                             'p=int(sys.argv[-1])\n'
                             'if "fail" in sys.argv: sys.exit(1)\n'
                             'HTTPServer(("127.0.0.1",p),BaseHTTPRequestHandler).serve_forever()\n')
        p = patch.object(panel, 'base_dir', return_value=self.root)
        p.start()
        self.addCleanup(p.stop)
        self.registry = panel.load_registry()
        self.registry['sources']['TEST'] = {'id':'TEST','checkout':str(self.checkout),'file':str(self.file)}
        self.addCleanup(self.stop_all)

    def stop_all(self):
        for service in self.registry['instances']:
            if panel.owned_pid(service):
                panel.stop_service(service, self.registry)
        # Reap any subprocesses created by this test process.
        while True:
            try:
                if not os.waitpid(-1, os.WNOHANG)[0]:
                    break
            except ChildProcessError:
                break

    def add(self, port=9999, args=None):
        return panel.add_service(self.registry, str(self.file), port, args, source='TEST', name='test')

    def port(self):
        with socket.socket() as sock:
            sock.bind(('127.0.0.1',0))
            return sock.getsockname()[1]

    def test_registration_and_no_delete_source(self):
        with patch.object(panel, 'endpoint_alive', return_value=False):
            service = self.add()
            self.assertEqual(panel.suggest_port(self.registry), 9998)
            with self.assertRaises(ValueError):
                panel.remove_source(self.registry, 'TEST')
            panel.delete_service(service, self.registry)
            panel.remove_source(self.registry, 'TEST')
        self.assertTrue(self.file.exists())
        self.assertEqual(self.registry['instances'], [])
        self.assertEqual(self.registry['sources'], {})

    def test_duplicate_port(self):
        with patch.object(panel, 'endpoint_alive', return_value=False):
            self.add()
            with self.assertRaises(ValueError):
                self.add()

    def test_process_fingerprint_prevents_unmanaged_stop(self):
        with patch.object(panel, 'endpoint_alive', return_value=True):
            service = {'port': 9999, 'pid': os.getpid(), 'starttime': 'wrong'}
            self.assertEqual(panel.status(service), 'PORT BUSY')
            with self.assertRaises(ValueError):
                panel.stop_service(service, self.registry)

    def test_registry_roundtrip(self):
        with patch.object(panel, 'endpoint_alive', return_value=False):
            self.add(args=['workspace'])
        self.assertEqual(panel.load_registry(), self.registry)

    def test_path_arguments(self):
        specs=[{'name':'database','type':'path','required':True}]
        path=self.root/'new.sqlite'
        self.assertEqual(panel.instance_arguments(specs,[str(path)],self.checkout),[str(path)])
        for invalid in ('',str(self.checkout/'data')):
            with self.assertRaises(ValueError):
                panel.instance_arguments(specs,[invalid],self.checkout)

    def test_two_instances_and_edit_rollback(self):
        first=self.add(self.port(),['workspace1'])
        panel.start_service(first,self.registry)
        second=self.add(self.port(),['workspace2'])
        panel.start_service(second,self.registry)
        self.assertNotEqual(first['id'],second['id'])
        self.assertNotEqual(first['pid'],second['pid'])
        self.assertEqual(panel.status(first),'RUNNING')
        self.assertEqual(panel.status(second),'RUNNING')
        old_port=first['port']
        new_port=self.port()
        with self.assertRaises(RuntimeError):
            panel.edit_service(first,self.registry,name='bad',port=new_port,args=['fail'],restart=True)
        self.assertEqual(first['port'],old_port)
        self.assertEqual(first['args'],['workspace1'])
        self.assertEqual(panel.status(first),'RUNNING')
        panel.edit_service(first,self.registry,name='new',port=new_port,args=['workspace3'],restart=True)
        self.assertEqual(first['port'],new_port)
        self.assertEqual(panel.status(first),'RUNNING')
        self.assertEqual(panel.status(second),'RUNNING')
        self.assertEqual(panel.load_registry(),self.registry)

    def test_git_update_and_rollback(self):
        def git(*args):
            return panel.git(self.checkout,*args)
        git('init','-q')
        git('config','user.email','test@local')
        git('config','user.name','Test')
        m={'manifest_version':'1.0.0','id':'TEST','name':'Test','version':'1.0.0',
           'entrypoint':'server.py','runtime':'python3','dependencies':[],'arguments':[]}
        manifest=self.checkout/'mcp.json'
        manifest.write_text(json.dumps(m))
        git('add','.')
        git('commit','-qm','initial')
        old=git('rev-parse','HEAD')
        self.registry['sources']['TEST'].update(version='1.0.0',revision=old)
        git('checkout','-qb','next')
        m['version']='1.1.0'
        manifest.write_text(json.dumps(m))
        git('commit','-qam','update')
        new=git('rev-parse','HEAD')
        self.file.write_text('raise RuntimeError("bad")\n')
        git('commit','-qam','broken')
        broken=git('rev-parse','HEAD')
        git('checkout','--detach',old)
        first=self.add(self.port())
        panel.start_service(first,self.registry)
        second=self.add(self.port())
        panel.start_service(second,self.registry)
        panel.update_source(self.registry,'TEST',new)
        self.assertEqual(git('rev-parse','HEAD'),new)
        self.assertEqual(self.registry['sources']['TEST']['version'],'1.1.0')
        with self.assertRaises(RuntimeError):
            panel.update_source(self.registry,'TEST',broken)
        self.assertEqual(git('rev-parse','HEAD'),new)
        for instance in (first,second):
            self.assertEqual(panel.status(instance),'RUNNING')


if __name__ == '__main__':
    unittest.main()
