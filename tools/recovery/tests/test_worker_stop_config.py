import importlib.util
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[3]
SOURCE = ROOT / 'onprem/controllers/recovery-controller/overlays/onprem/build_worker_stop_config.py'
spec = importlib.util.spec_from_file_location('worker_stop_config', SOURCE)
module = importlib.util.module_from_spec(spec)
spec.loader.exec_module(module)


class WorkerStopConfigTests(unittest.TestCase):
    def prepare(self, root, clusters=('eks-a', 'eks-b', 'eks-c')):
        template = root / 'config.json'
        template.write_text(json.dumps({'mode': 'execute', 'worker_stop_input': {'enabled': True}, 'vpn_hold': {'enabled':True,'contracts_confirmed':True,'stable_seconds':30}}))
        for cluster in clusters:
            folder = root / cluster
            folder.mkdir()
            (folder / 'server').write_text(f'https://{cluster}.example.test')
            (folder / 'token').write_text(f'{cluster}-secret-value')
            (folder / 'ca.crt').write_text('mock-ca')
        return template

    @patch.object(module.ssl, 'create_default_context')
    def test_vpn_cannot_silently_default_off(self, tls):
        for vpn in (None, {'enabled': False}, {'enabled': True, 'contracts_confirmed': False}):
            with tempfile.TemporaryDirectory() as folder:
                root = Path(folder)
                template = self.prepare(root)
                config = json.loads(template.read_text())
                if vpn is None: config.pop('vpn_hold')
                else: config['vpn_hold'] = vpn
                template.write_text(json.dumps(config))
                with self.assertRaisesRegex(ValueError, 'vpn_hold'):
                    module.build(template, root)

    @patch.object(module.ssl, 'create_default_context')
    def test_runtime_config_uses_exact_worker_paths_without_token_values(self, tls):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            template = self.prepare(root)
            result = module.build(template, root)
            self.assertEqual(set(result['worker_stop_input']['workers']), {'eks-a', 'eks-b', 'eks-c'})
            for cluster, entry in result['worker_stop_input']['workers'].items():
                self.assertEqual(entry, {'server': f'https://{cluster}.example.test',
                    'ca_file': str(root / cluster / 'ca.crt'), 'token_file': str(root / cluster / 'token')})
            self.assertNotIn('secret-value', json.dumps(result))
            self.assertEqual(tls.call_count, 3)
            self.assertNotIn('workers', json.loads(template.read_text())['worker_stop_input'])

    @patch.object(module.ssl, 'create_default_context')
    def test_missing_c_mount_is_rejected(self, tls):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            template = self.prepare(root, ('eks-a', 'eks-b'))
            with self.assertRaises(FileNotFoundError):
                module.build(template, root)

    @patch.object(module.ssl, 'create_default_context')
    def test_c_is_loaded_when_mounted_and_requires_complete_credentials(self, tls):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            template = self.prepare(root, ('eks-a', 'eks-b', 'eks-c'))
            result = module.build(template, root)
            workers = result['worker_stop_input']['workers']
            self.assertEqual(set(workers), {'eks-a', 'eks-b', 'eks-c'})
            self.assertEqual(workers['eks-c']['token_file'], str(root / 'eks-c/token'))
            self.assertNotIn('secret-value', json.dumps(result))
            (root / 'eks-c/token').unlink()
            with self.assertRaises(FileNotFoundError):
                module.build(template, root)

    @patch.object(module.ssl, 'create_default_context')
    def test_missing_worker_credentials_fail_before_config_is_returned(self, tls):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            template = self.prepare(root)
            (root / 'eks-b/token').unlink()
            with self.assertRaises(FileNotFoundError):
                module.build(template, root)

    @patch.object(module.ssl, 'create_default_context')
    def test_non_https_endpoint_and_embedded_credentials_are_rejected(self, tls):
        for server in ['http://worker.test', 'https://user:password@worker.test', 'https://worker.test/path']:
            with self.subTest(server=server), tempfile.TemporaryDirectory() as folder:
                root = Path(folder)
                template = self.prepare(root)
                (root / 'eks-a/server').write_text(server)
                with self.assertRaises(ValueError):
                    module.build(template, root)

    def test_invalid_ca_is_not_bypassed(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            template = self.prepare(root)
            with self.assertRaises(Exception):
                module.build(template, root)

    @patch.object(module.ssl, 'create_default_context')
    def test_empty_token_fails(self, tls):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            template = self.prepare(root)
            (root / 'eks-a/token').write_text('  ')
            with self.assertRaises(ValueError):
                module.build(template, root)


if __name__ == '__main__':
    unittest.main()
