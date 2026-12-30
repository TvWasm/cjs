"""Offline publishing regression checks; never write to real site releases."""
import json
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


class PublishingTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.site = self.root / 'sites/tv.cctv.com'
        self.site.mkdir(parents=True)
        original = ROOT / 'sites/tv.cctv.com'
        for name in ('site.json', 'main.js', 'plugin.json'):
            shutil.copy2(original / name, self.site / name)
        shutil.copytree(original / 'dist', self.site / 'dist')
        (self.root/'native').mkdir()
        shutil.copy2(ROOT/'native/profiles.json',self.root/'native/profiles.json')
        self.base = 'https://plugins.example.test/releases/stable'

    def tool(self, name, *args, success=True):
        result = subprocess.run([sys.executable, str(ROOT / 'tools' / name),
                                 '--root', str(self.root), '--base-url', self.base, *args],
                                capture_output=True, text=True)
        self.assertEqual(result.returncode == 0, success, result.stdout + result.stderr)
        return result

    def test_custom_hosting_preserves_runtime_bytes(self):
        before = (self.site / 'dist/runtime.json').read_bytes()
        self.tool('build_plugin.py')
        self.tool('verify_plugin.py')
        self.assertEqual(before, (self.site / 'dist/runtime.json').read_bytes())
        catalog = json.loads((self.root / 'catalog.json').read_text())
        self.assertEqual(catalog['sites'][0]['sources'], [self.base + '/cctv.cjs'])
        self.assertFalse((self.root / 'plugin.json').exists())

    def test_catalog_only_preserves_site_releases_without_duplicate_registry(self):
        self.tool('build_plugin.py')
        before = {p: p.read_bytes() for p in self.site.rglob('*') if p.is_file()}
        alias = (self.root / 'cctv.cjs').read_bytes()
        self.tool('build_plugin.py', '--catalog-only')
        self.tool('verify_plugin.py')
        self.assertFalse((self.root / 'plugin.json').exists())
        self.assertEqual(alias, (self.root / 'cctv.cjs').read_bytes())
        self.assertEqual(before, {p: p.read_bytes() for p in self.site.rglob('*') if p.is_file()})

    def test_direct_import_carries_playback_without_a_cached_catalog(self):
        self.tool('build_plugin.py')
        root_alias = self.root / 'cctv.cjs'
        version = (self.site / 'version.cjs').read_bytes()
        probe = json.loads(version)
        self.assertNotIn('site', probe)
        root_alias.write_bytes(version)
        self.tool('verify_plugin.py', success=False)
        self.tool('build_plugin.py', '--catalog-only')
        descriptor = json.loads(root_alias.read_bytes())
        routing = descriptor.pop('site')
        self.assertEqual(descriptor, probe)
        self.assertEqual(routing['playback']['page'].format(id='cctv2'), 'https://tv.cctv.com/live/cctv2/')
        self.assertEqual((self.site / 'version.cjs').read_bytes(), version)
        self.tool('verify_plugin.py')

    def test_changed_script_requires_version_bump_without_partial_publication(self):
        runtime = (self.site / 'dist/runtime.json').read_bytes()
        with (self.site / 'main.js').open('a', encoding='utf-8') as output:
            output.write('\n// changed release\n')
        result = self.tool('build_plugin.py', success=False)
        self.assertIn('increase version', result.stderr)
        self.assertEqual(runtime, (self.site / 'dist/runtime.json').read_bytes())
        self.assertFalse((self.root / 'catalog.json').exists())
        config_path = self.site / 'site.json'
        config = json.loads(config_path.read_text())
        config['version'] += 1
        config['jsApi'] = 'ku9'
        config_path.write_text(json.dumps(config), encoding='utf-8')
        self.tool('build_plugin.py')
        self.tool('verify_plugin.py')

    def test_corrupt_artifact_is_rejected(self):
        self.tool('build_plugin.py')
        (self.site / 'dist/armv7-perf/cctv.so').write_bytes(b'truncated')
        self.tool('verify_plugin.py', success=False)

    def test_additive_native_profile_does_not_require_version_bump(self):
        manifest_path = self.site / 'plugin.json'
        manifest = json.loads(manifest_path.read_text())
        manifest['files'] = [item for item in manifest['files'] if item.get('profile') != 'x86']
        manifest_path.write_text(json.dumps(manifest), encoding='utf-8')
        self.tool('build_plugin.py')
        self.tool('verify_plugin.py')
        rebuilt = json.loads(manifest_path.read_text())
        self.assertIn('x86', {item['abi'] for item in rebuilt['files']})

    def test_native_profile_can_be_limited_to_selected_sites(self):
        profiles_path = self.root / 'native/profiles.json'
        profiles = json.loads(profiles_path.read_text())
        next(profile for profile in profiles if profile['id'] == 'x86')['sites'] = ['other.example']
        profiles_path.write_text(json.dumps(profiles), encoding='utf-8')
        config_path = self.site / 'site.json'
        config = json.loads(config_path.read_text())
        config['version'] += 1
        config_path.write_text(json.dumps(config), encoding='utf-8')
        self.tool('build_plugin.py')
        self.tool('verify_plugin.py')
        manifest = json.loads((self.site / 'plugin.json').read_text())
        self.assertNotIn('x86', {item['abi'] for item in manifest['files']})

    def test_manifest_cannot_escape_root(self):
        self.tool('build_plugin.py')
        path = self.site / 'plugin.json'
        manifest = json.loads(path.read_text())
        manifest['files'][0]['url'] = self.base + '/%2e%2e/outside.json'
        path.write_text(json.dumps(manifest), encoding='utf-8')
        result = self.tool('verify_plugin.py', success=False)
        self.assertIn('outside --root', result.stderr)


if __name__ == '__main__':
    unittest.main()
