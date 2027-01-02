"""Find-only packages for data-preserving upgrades (#298): no nofind build/pack, safe manifest, flash guards."""
from pathlib import Path
import hashlib
import json
import os
import sys
import tempfile
import unittest
from types import SimpleNamespace
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'tools'))
from tb import flash, package  # noqa: E402
from tb.sources import SourceError  # noqa: E402


class WritePlan(unittest.TestCase):
    def test_full_has_both_writes(self):
        plan = package.write_plan('_a', False, False)
        self.assertEqual(plan['first']['super'], 'super_nofind.img')
        self.assertEqual(plan['first']['vbmeta_system_a'], 'vbmeta_system_nofind.img')
        self.assertEqual(plan['after_setup'], {'vbmeta_system_a': 'vbmeta_system_find.img', 'super': 'super_find.img'})

    def test_find_only_has_no_first_or_nofind(self):
        plan = package.write_plan('_a', True, True)
        self.assertNotIn('first', plan)
        self.assertEqual(set(plan), {'after_setup', 'never'})
        self.assertNotIn('nofind', json.dumps(plan))
        self.assertEqual(plan['after_setup']['super'], 'super_find.img')

    def test_cannot_mix_find_only_with_nofind(self):
        with self.assertRaisesRegex(SourceError, '不能再指定 --nofind'):
            package.build(nofind_dir='somewhere', find_only=True)


class Assemble(unittest.TestCase):
    def setUp(self):
        self.t = tempfile.TemporaryDirectory()
        self.addCleanup(self.t.cleanup)
        self.root = self.t.name
        self.find = os.path.join(self.root, 'find')
        self.out = os.path.join(self.root, 'out')
        self.lenovo = os.path.join(self.root, 'lenovo')
        self.xiaomi = os.path.join(self.root, 'xiaomi')
        for d in (self.find, self.out, self.lenovo, self.xiaomi):
            os.makedirs(d)
        images = {}
        for n in package.LOGICAL:
            images[n] = self.image(n, b'x' * 4)
        for n in package.COMMON:
            images[n] = self.image(n, b'x' * 4)
        images['vbmeta_system'] = self.image('vbmeta_system', b'v' * 4)
        self.bc = {
            'find': {
                'images': images,
                'inputs': {'lenovo': self.lenovo},
                'checks': [],
                'verity': True,
                'rollback': {},
            },
        }
        self.fwv = {
            'find': {
                'version': 'OS4.0.14.0.XPZCNXM',
                'find_device': True,
                'debug': False,
                'xiaomi': self.xiaomi,
            },
        }
        with open(os.path.join(self.lenovo, 'lenovo.json'), 'w') as f:
            json.dump({'source': 'test'}, f)
        with open(os.path.join(self.xiaomi, 'xiaomi.json'), 'w') as f:
            json.dump({'metadata': {'post-build': 'fingerprint'}}, f)

    def image(self, name, data):
        with open(os.path.join(self.find, name + '.img'), 'wb') as f:
            f.write(data)
        return {'bytes': len(data), 'sha256': hashlib.sha256(data).hexdigest()}

    def test_find_only_package_contains_only_find_images(self):
        supers = {n + '_a': [(0, 4)] for n in package.LOGICAL}

        def fake_super(path, *_a):
            with open(path, 'wb') as f:
                f.write(b'x' * 4)

        with mock.patch.object(package.make_super, 'build', side_effect=fake_super), \
                mock.patch.object(package.layout, 'parse_lp', return_value=supers):
            m = package._assemble(self.out, self.bc, self.fwv, {'testkey': 'none'}, {'chip_serial': 'test'},
                                  '_a', 16, self.find, None, True)
        files = set(m['files'])
        self.assertIn('super_find.img', files)
        self.assertIn('vbmeta_system_find.img', files)
        self.assertTrue(files)
        self.assertFalse(any('nofind' in f for f in files))
        self.assertNotIn('nofind', json.dumps(m['inputs']))
        self.assertNotIn('nofind', json.dumps(m['supers']))
        self.assertTrue(m['find_only'])
        self.assertNotIn('first', m['plan'])


class UpgradePlan(unittest.TestCase):
    def test_find_only_base_has_common_boot_chain_and_optional_abl(self):
        m = {'find_only': True, 'device': {'abl': None}, 'plan': {'after_setup': {}}}
        base = flash.upgrade_base_plan(m, '_a')
        self.assertEqual(set(base), {f'{n}_a' for n in package.COMMON})
        self.assertNotIn('super', base)
        self.assertNotIn('vbmeta_system_a', base)
        m['device']['abl'] = {'replace': True}
        self.assertEqual(flash.upgrade_base_plan(m, '_a')['abl_a'], 'abl.img')

    def test_full_base_comes_from_first_plan(self):
        first = {'super': 'super_nofind.img', 'vbmeta_system_a': 'vbmeta_system_nofind.img', 'boot_a': 'boot.img'}
        m = {'find_only': False, 'device': {}, 'plan': {'first': first, 'after_setup': {}}}
        self.assertIs(flash.upgrade_base_plan(m, '_a'), first)

    def test_find_only_upgrade_plan_writes_find_super_without_first_plan(self):
        version = 'OS4.0.14.0.XPZCNXM'
        slot = '_a'
        boot = b'b' * 4
        boot_sha = hashlib.sha256(boot).hexdigest()
        vs = b'v' * 4
        head = b's' * flash.HEAD
        after = {f'vbmeta_system{slot}': 'vbmeta_system_find.img', 'super': 'super_find.img'}
        files = {f'{n}.img': {'bytes': len(boot), 'sha256': boot_sha}
                 for n in package.COMMON}
        fp = {'vbmeta_system': hashlib.sha256(vs).hexdigest(), 'vbmeta_system_bytes': len(vs),
              'super_head': hashlib.sha256(head).hexdigest()}
        m = {
            'find_only': True,
            'device': {'slot': slot, 'abl': None},
            'inputs': {'xiaomi': {'version': version}},
            'plan': {'after_setup': after},
            'files': files,
        }
        rec = {'stage': 'after-setup', 'version': version, 'fp': fp, 'pending': None}

        class Src:
            def read_range(self, name, off, length):
                if name == f'vbmeta_system{slot}':
                    return vs[:length]
                if name == 'super':
                    return head[:length]
                return boot[:length]

        with mock.patch.object(flash, 'target'):
            plan, old, matched = flash.upgrade_plan(Src(), 'package', m, slot, rec)
        self.assertEqual(plan, after)
        self.assertEqual(old, version)
        self.assertEqual(matched, fp)
        self.assertNotIn('nofind', json.dumps(plan))


class Guards(unittest.TestCase):
    def test_first_and_after_setup_reject_before_device_access(self):
        for stage in ('first', 'after-setup'):
            with self.subTest(stage=stage), \
                    mock.patch.object(flash, 'refuse_with_freedom'), \
                    mock.patch.object(flash, 'load_package', return_value={'find_only': True}):
                with self.assertRaisesRegex(SourceError, '需要完整刷机包'):
                    flash.run(object(), 'package', stage)

    def test_system_variant_nofind_rejects_before_device_access(self):
        with mock.patch.object(flash, 'load_package', return_value={'find_only': True}):
            with self.assertRaisesRegex(SourceError, '需要完整刷机包'):
                flash.run_system(object(), 'package', variant='nofind')

    def test_system_record_nofind_rejects_before_reading_images(self):
        m = {'find_only': True, 'device': {'slot': '_a', 'chip_serial': 'test'}}
        rec = {'stage': 'after-setup', 'find': False, 'version': 'OS4.0.14.0.XPZCNXM'}
        with mock.patch.object(flash, 'load_package', return_value=m), \
                mock.patch.object(flash, 'precheck'), \
                mock.patch.object(flash, 'freedom_present', return_value=['ARMADA_BOOT']), \
                mock.patch.object(flash, 'table_of', return_value={}), \
                mock.patch.object(flash, 'device_backup', return_value=('backup', {})), \
                mock.patch.object(flash, 'read_record', return_value=rec):
            with self.assertRaisesRegex(SourceError, '需要完整刷机包'):
                flash.run_system(SimpleNamespace(parts={}), 'package')

    def test_system_find_is_not_rejected(self):
        version = 'OS4.0.14.0.XPZCNXM'
        m = {
            'find_only': True,
            'device': {'slot': '_a', 'chip_serial': 'test'},
            'inputs': {'xiaomi': {'version': version}},
        }

        class ReachedImageRead(Exception):
            pass

        cases = [('explicit find', 'find', True), ('record find', None, True),
                 ('explicit find overrides nofind record', 'find', False)]
        for label, variant, rec_find in cases:
            with self.subTest(label=label), \
                    mock.patch.object(flash, 'load_package', return_value=m), \
                    mock.patch.object(flash, 'precheck'), \
                    mock.patch.object(flash, 'freedom_present', return_value=['ARMADA_BOOT']), \
                    mock.patch.object(flash, 'table_of', return_value={}), \
                    mock.patch.object(flash, 'device_backup', return_value=('backup', {})), \
                    mock.patch.object(flash, 'read_record',
                                      return_value={'stage': 'after-setup', 'find': rec_find, 'version': version}), \
                    mock.patch.object(flash.check, 'partition_vbmeta', side_effect=ReachedImageRead('reached')):
                with self.assertRaisesRegex(ReachedImageRead, 'reached'):
                    flash.run_system(SimpleNamespace(parts={}), 'package', variant=variant)

    def test_full_package_is_not_rejected(self):
        m = {'find_only': False}
        flash.refuse_find_only(m, 'flash --stage first ')


if __name__ == '__main__':
    unittest.main()
