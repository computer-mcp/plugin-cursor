import hashlib
import importlib.util
import io
import json
from pathlib import Path
import shutil
import stat
import subprocess
import sys
import tempfile
import tomllib
import unittest
from unittest.mock import patch
import zipfile
from scripts.test_plugin import host_smoke_command
from support import PEER, clean_environment, packaged_root

ROOT=Path(__file__).resolve().parent.parent
spec=importlib.util.spec_from_file_location('build_package',ROOT/'scripts/build_package.py')
builder=importlib.util.module_from_spec(spec);spec.loader.exec_module(builder)

class PackageTests(unittest.TestCase):
    def test_installed_smoke_binds_peer_to_the_adapter_python(self):
        with tempfile.TemporaryDirectory() as directory:
            stage = Path(directory).resolve()
            (stage / 'verify-package.py').touch()
            python = [sys.executable, '-B']
            with patch.dict('os.environ', {'COMPUTER_MCP_TEST_HOST': str(stage)}):
                with host_smoke_command(python, stage / 'cursor.zip') as command:
                    vendor_flag, vendor_id, vendor_path, runtime_flag, runtime_id, runtime = command[-6:]
                    self.assertEqual((vendor_flag, vendor_id, runtime_flag, runtime_id),
                                     ('--bind', 'cursor-agent', '--bind', 'python-runtime'))
                    self.assertEqual(runtime, str(Path(sys.executable).resolve()))
                    vendor = Path(vendor_path)
                    self.assertEqual(vendor.read_bytes().split(b'\n', 1)[0], f'#!{runtime}'.encode())
                    signature = json.loads((ROOT / 'cursor-vendor-execution.json').read_text())
                    # The peer must start even when PATH cannot provide Python.
                    result = subprocess.check_output(
                        [vendor_path, *signature['probe']], env={'PATH': str(stage)}, timeout=5)
                    self.assertEqual(result.decode(), signature['version_stdout'])
            self.assertFalse(vendor.exists())

    def test_reproducible_archive_and_executable_mode(self):
        first,manifest=builder.package_bytes(ROOT)
        self.assertEqual(first,builder.package_bytes(ROOT)[0])
        self.assertIs(type(manifest['plugin_api']),int)
        self.assertEqual(manifest['plugin_api'],1)
        with zipfile.ZipFile(io.BytesIO(first)) as archive:
            names=archive.namelist()
            self.assertIn('computer-mcp-plugin.toml',names)
            self.assertEqual(tomllib.loads(archive.read('computer-mcp-plugin.toml').decode()),manifest)
            self.assertIn('cli-tree.json',names)
            self.assertIn('bin/plugin_runtime.py',names)
            signature = json.loads(archive.read('cursor-vendor-execution.json'))
            tree = json.loads(archive.read('cli-tree.json'))
            self.assertEqual(signature, {
                'capability': 'io.github.computer-mcp/vendor-execution-v1',
                'dependency': 'cursor-agent',
                'tools': {
                    'cursor.acp.prompt': 'acquire',
                    'cursor.acp.session.open': 'acquire',
                    'cursor.acp.session.prompt': 'prompt',
                    'cursor.acp.session.prompt.start': 'detached_prompt',
                    'cursor.acp.session.prompt.result': 'observe',
                    'cursor.acp.session.list': 'observe',
                    'cursor.acp.session.mode': 'mode',
                    'cursor.acp.session.cancel': 'stop',
                    'cursor.acp.session.close': 'close',
                    'cursor.acp.events.read': 'observe',
                    'cursor.acp.requests.list': 'observe',
                    'cursor.acp.requests.respond': 'answer',
                },
                'probe': ['--version'],
                'workload': ['acp'],
                'version_stdout': next(check['stdout'] for check in tree['executable_checks']
                                       if check['args'] == ['--version']),
            })
            self.assertIn(signature['dependency'], {dependency['id'] for dependency in manifest['dependencies']})
            [acp] = manifest['mcp']
            self.assertEqual((acp['id'], acp['transport']), ('acp', 'stdio'))
            declaration = acp['vendor_execution']
            self.assertEqual(declaration['signature'], 'cursor-vendor-execution.json')
            self.assertEqual(declaration['dependency'], signature['dependency'])
            self.assertEqual({name for name, effect in signature['tools'].items() if effect == 'observe'},
                             set(acp['tool_requirements']))
            self.assertEqual(set(declaration['files']), {
                declaration['signature'], acp['executable']['path'], 'bin/cursor_vendor_execution.py',
                'bin/plugin_runtime.py', 'cli-tree.json',
            })
            for name, digest in declaration['files'].items():
                self.assertEqual(archive.read(name), (ROOT / name).read_bytes())
                self.assertEqual(hashlib.sha256(archive.read(name)).hexdigest(), digest)
            assets={'.github/assets/logo/logo-light.png', '.github/assets/logo/logo-dark.png'}
            self.assertEqual({name for name in names if name.startswith('.github/')},assets)
            for name in assets:
                self.assertEqual(archive.read(name),(ROOT/name).read_bytes())
            for entry in archive.infolist():
                if entry.filename not in assets:
                    self.assertFalse(any(p.startswith('.') or p=='__pycache__' for p in Path(entry.filename).parts))
                self.assertFalse(entry.filename.endswith(('.pyc','.pyo')))
                expected=0o755 if entry.filename==f"bin/{manifest['id']}-mcp-adapter" else 0o644
                self.assertEqual(stat.S_IMODE(entry.external_attr>>16),expected)
            with tempfile.TemporaryDirectory() as temp:
                archive.extractall(temp)
                command=[sys.executable,str(Path(temp)/f"bin/{manifest['id']}-mcp-adapter"),'--version']
                result=subprocess.run(command,capture_output=True,text=True,timeout=3)
                self.assertEqual(result.returncode,0,result.stderr)
                self.assertEqual(result.stdout.strip(),manifest['version'])
    def test_bytecode_and_local_metadata_cannot_change_release_bytes(self):
        before,_=builder.package_bytes(ROOT)
        with tempfile.TemporaryDirectory() as temp:
            copy=Path(temp)/'source';copy.mkdir()
            for name in builder.INCLUDE:
                source=ROOT/name
                if source.is_dir():shutil.copytree(source,copy/name)
                else:
                    (copy/name).parent.mkdir(parents=True,exist_ok=True)
                    shutil.copyfile(source,copy/name)
            (copy/'.github/assets/logo/unlisted.png').write_bytes(b'not-release-content')
            cache=copy/'bin/__pycache__';cache.mkdir(exist_ok=True)
            (cache/'arbitrary.pyc').write_bytes(b'not-release-content')
            (copy/'bin/.DS_Store').write_bytes(b'not-release-content')
            self.assertEqual(before,builder.package_bytes(copy)[0])
    def test_packaged_cli_binding_preserves_prompt_and_json_output(self):
        package = packaged_root()
        manifest = tomllib.loads((package / 'computer-mcp-plugin.toml').read_text())
        [cli] = manifest['cli']
        self.assertEqual(cli['id'], 'agent')
        self.assertEqual(cli['executable'], {'dependency': 'cursor-agent'})
        self.assertEqual(cli['tree']['kind'], 'file')
        tree = json.loads((package / cli['tree']['path']).read_text())
        print_command = next(command for command in tree['commands'] if command['id'] == 'print')
        self.assertIs(print_command['executable'], True)
        self.assertEqual(print_command['path'], [])
        self.assertEqual(print_command['stdout'], 'json')
        self.assertEqual([parameter['name'] for parameter in print_command['parameters']
                          if parameter['required']], ['prompt'])
        for parameter in print_command['parameters']:
            if parameter['name'] != 'prompt':
                self.assertIs(parameter.get('default', False), False)
        tokens = print_command['argv']
        self.assertEqual(tokens[-2:], [
            {'kind': 'literal', 'value': '--'}, {'kind': 'positional', 'parameter': 'prompt'},
        ])
        argv = [token['value'] for token in tokens if token['kind'] == 'literal']
        self.assertEqual(argv, ['-p', '--output-format=json', '--'])
        prompt = "--leading 'quotes' 中文\nfixture"
        with tempfile.TemporaryDirectory() as directory:
            cwd = Path(directory).resolve()
            env = clean_environment(cwd)
            [version] = tree['executable_checks']
            probe = subprocess.check_output([str(PEER), *version['args']], cwd=cwd, env=env, timeout=5)
            self.assertEqual(probe.decode(), version['stdout'])
            result = subprocess.check_output([str(PEER), *argv, prompt], cwd=cwd, env=env, timeout=5)
            self.assertEqual(json.loads(result), {'argv': [*argv, prompt], 'cwd': str(cwd)})
            self.assertEqual((cwd / 'cursor-cli-write').read_text(), 'written')

if __name__=='__main__':unittest.main()
