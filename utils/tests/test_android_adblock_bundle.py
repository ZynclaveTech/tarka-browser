"""A2 Task 1: the adblock list bundle (android/adblock/bundle.py). Lists and
uBlock Origin's scriptlets and redirect resources are bundled as text in one
zip, signed with Ed25519; phones verify and compile it (spec §4). These tests
run offline."""
import hashlib
import io
import json
import os
import pathlib
import re
import subprocess
import sys
import tempfile
import textwrap
import unittest
import zipfile

ADBLOCK = pathlib.Path(__file__).resolve().parents[2] / 'android' / 'adblock'
sys.path.insert(0, str(ADBLOCK))
import bundle  # noqa: E402
import ed25519  # noqa: E402

# RFC 8032 §7.1, TEST 1 and TEST 2.
RFC_SECRET1 = bytes.fromhex('9d61b19deffd5a60ba844af492ec2cc44449c5697b326919703bac031cae7f60')
RFC_PUBLIC1 = bytes.fromhex('d75a980182b10ab7d54bfed3c964073a0ee172f3daa62325af021a68f707511a')
RFC_SIG1 = bytes.fromhex('e5564300c360ac729086e2cc806e828a84877f1eb8e5d974d873e06522490155'
                         '5fb8821590a33bacc61e39701cf9b46bd25bf5f0595bbe24655141438e7a100b')
RFC_SECRET2 = bytes.fromhex('4ccd089b28ff96da9db6c346ec114e0f5b8a319f35aba624da8cf6ed4fb8a6fb')
RFC_PUBLIC2 = bytes.fromhex('3d4017c3e843895a92b70aa74d1b7ebc9c982ccf2ec4968cc0cd55f12af4660c')
RFC_SIG2 = bytes.fromhex('92a009a9f0d4cab8720e820b5f642540a2b27b5416503f8fb3762223ebdb69da'
                         '085ac1e43e15996e458f3613d0f11d8c387b2eaeb4302aeeb00d291612bb0c00')


class TestEd25519(unittest.TestCase):
    def test_rfc8032_vectors(self):
        self.assertEqual(ed25519.secret_to_public(RFC_SECRET1), RFC_PUBLIC1)
        self.assertEqual(ed25519.sign(RFC_SECRET1, b''), RFC_SIG1)
        self.assertTrue(ed25519.verify(RFC_PUBLIC1, b'', RFC_SIG1))
        self.assertEqual(ed25519.sign(RFC_SECRET2, b'\x72'), RFC_SIG2)
        self.assertTrue(ed25519.verify(RFC_PUBLIC2, b'\x72', RFC_SIG2))

    def test_wrong_message_or_key_fails(self):
        self.assertFalse(ed25519.verify(RFC_PUBLIC2, b'\x73', RFC_SIG2))
        self.assertFalse(ed25519.verify(RFC_PUBLIC1, b'\x72', RFC_SIG2))


class TestPreprocess(unittest.TestCase):
    def pre(self, text, files=None):
        files = files or {}
        return bundle.preprocess(text, 'https://lists.example/filters/main.txt',
                                 lambda url: files[url])

    def test_mobile_and_chromium_blocks_kept(self):
        out = self.pre('a\n!#if env_mobile\nb\n!#endif\n!#if env_chromium && !env_firefox\nc\n!#endif\n')
        self.assertEqual(out.split(), ['a', 'b', 'c'])

    def test_other_platform_blocks_dropped(self):
        out = self.pre('a\n!#if env_firefox\nb\n!#else\nc\n!#endif\n!#if cap_html_filtering\nd\n!#endif\n')
        self.assertEqual(out.split(), ['a', 'c'])

    def test_nested_and_unknown_tokens(self):
        out = self.pre('!#if env_mobile\n!#if adguard_app_android\nx\n!#endif\ny\n!#endif\n!#if (env_safari || env_mobile)\nz\n!#endif\n')
        self.assertEqual(out.split(), ['y', 'z'])

    def test_desktop_drops_mobile_blocks(self):
        out = bundle.preprocess('!#if env_mobile\nm\n!#else\nd\n!#endif\n',
                                'https://lists.example/f.txt', platform='desktop')
        self.assertEqual(out.split(), ['d'])

    def test_android_keeps_mobile_blocks(self):
        out = bundle.preprocess('!#if env_mobile\nm\n!#else\nd\n!#endif\n',
                                'https://lists.example/f.txt', platform='android')
        self.assertEqual(out.split(), ['m'])

    def test_desktop_include_keeps_the_platform(self):
        files = {'https://lists.example/inc.txt': '!#if env_mobile\nm\n!#endif\nk\n'}
        out = bundle.preprocess('!#include inc.txt\n', 'https://lists.example/f.txt',
                                lambda url: files[url], platform='desktop')
        self.assertEqual(out.split(), ['k'])

    def test_build_rejects_unknown_platform(self):
        with self.assertRaises(ValueError):
            bundle.build('/nonexistent', platform='ios')

    def test_same_origin_include_inlined(self):
        files = {'https://lists.example/filters/part.txt': 'p1\n!#if env_firefox\np2\n!#endif\n'}
        out = self.pre('a\n!#include part.txt\nb\n', files)
        self.assertEqual(out.split(), ['a', 'p1', 'b'])

    def test_cross_origin_include_refused(self):
        with self.assertRaises(ValueError):
            self.pre('!#include https://elsewhere.example/x.txt\n')


def fixture_lists():
    return [
        bundle.List('ublock-filters', 'https://u.example/filters.txt', 1, 'example.com##.ad\n'),
        bundle.List('easylist', 'https://e.example/easylist.txt', 0, '||ads.example^\n'),
    ]


RESOURCES = [{'name': 'noop.js', 'aliases': [], 'kind': {'mime': 'application/javascript'},
              'content': 'KGZ1bmN0aW9uKCkge30pKCk='}]


class TestBundle(unittest.TestCase):
    def setUp(self):
        self.data = bundle.make_zip(fixture_lists(), RESOURCES, '2026-10-20T02:30:00Z', '1.75.0')

    def test_entries(self):
        names = zipfile.ZipFile(io.BytesIO(self.data)).namelist()
        self.assertEqual(sorted(names), ['lists/easylist.txt', 'lists/ublock-filters.txt',
                                         'manifest.json', 'resources.json'])

    def test_manifest(self):
        z = zipfile.ZipFile(io.BytesIO(self.data))
        m = json.loads(z.read('manifest.json'))
        self.assertEqual(m['format'], 1)
        self.assertEqual(m['created'], '2026-10-20T02:30:00Z')
        self.assertEqual(m['ubo_tag'], '1.75.0')
        by = {e['name']: e for e in m['lists']}
        self.assertEqual(by['ublock-filters']['permission'], 1)
        self.assertEqual(by['easylist']['permission'], 0)
        self.assertEqual(by['easylist']['sha256'],
                         hashlib.sha256(b'||ads.example^\n').hexdigest())
        self.assertEqual(m['resources_sha256'], hashlib.sha256(z.read('resources.json')).hexdigest())

    def test_deterministic(self):
        again = bundle.make_zip(fixture_lists(), RESOURCES, '2026-10-20T02:30:00Z', '1.75.0')
        self.assertEqual(self.data, again)


class TestPlatformInManifest(unittest.TestCase):
    def test_the_manifest_names_the_platform(self):
        for platform in ('android', 'desktop'):
            data = bundle.make_zip(fixture_lists(), RESOURCES, '2026-10-20T02:30:00Z', '1.75.0', platform=platform)
            self.assertEqual(bundle.manifest_of(data)['platform'], platform)

    def test_build_records_its_platform(self):
        import inspect
        self.assertIn('make_zip(lists, resources, created, pin[\'tag\'], platform=platform)',
                      inspect.getsource(bundle.build))


class TestSignVerify(unittest.TestCase):
    def setUp(self):
        self.data = bundle.make_zip(fixture_lists(), RESOURCES, '2026-10-20T02:30:00Z', '1.75.0')
        self.index = bundle.make_index(self.data, 'lists-20261020.zip', RFC_SECRET1)

    def test_index_fields(self):
        self.assertEqual(self.index['format'], 1)
        self.assertEqual(self.index['file'], 'lists-20261020.zip')
        self.assertEqual(self.index['size'], len(self.data))
        self.assertEqual(self.index['created'], '2026-10-20T02:30:00Z')

    def test_good_bundle_verifies(self):
        self.assertEqual(bundle.check(self.data, self.index, RFC_PUBLIC1), None)

    def test_flipped_byte_refused(self):
        bad = bytearray(self.data)
        bad[len(bad) // 2] ^= 1
        self.assertIsNotNone(bundle.check(bytes(bad), self.index, RFC_PUBLIC1))

    def test_other_key_refused(self):
        self.assertIsNotNone(bundle.check(self.data, self.index, RFC_PUBLIC2))

    def test_oversize_refused(self):
        index = dict(self.index, size=17 * 1024 * 1024)
        self.assertIsNotNone(bundle.check(self.data, index, RFC_PUBLIC1))


class TestSpecLists(unittest.TestCase):
    def test_lists_and_permissions(self):
        spec = {name: perm for name, perm in bundle.LISTS}
        self.assertEqual(spec, {
            'ublock-filters': 1, 'ublock-privacy': 1, 'ublock-badware': 1,
            'ublock-quick-fixes': 1, 'ublock-unbreak': 1,
            'easylist': 0, 'easyprivacy': 0, 'IND-0': 0})



WORKFLOW = ADBLOCK.parents[1] / '.github' / 'workflows' / 'android-adblock-lists.yml'


class TestWorkflow(unittest.TestCase):
    """A2 Task 2: the daily job that signs and publishes the bundle on
    gettarka.com (spec §4: it must not depend on the Mac being on)."""

    def setUp(self):
        self.y = WORKFLOW.read_text()

    def test_workflow_runs_daily_or_by_hand_only(self):
        self.assertIn("cron: '30 2 * * *'", self.y)
        self.assertIn('workflow_dispatch:', self.y)
        for trigger in ('push:', 'pull_request', 'pull_request_target'):
            self.assertNotIn(trigger, self.y)

    def test_workflow_signs_with_the_secret_and_checks_first(self):
        self.assertIn('secrets.TARK_LISTS_SIGNING_KEY', self.y)
        self.assertLess(self.y.index('listtool/target/release/listtool check'), self.y.index('bundle.py sign'))
        self.assertIn('bundle.py verify', self.y)
        self.assertIn('lists_pubkey.txt', self.y)

    def test_workflow_publishes_with_its_own_identity_never_static_keys(self):
        self.assertIn('id-token: write', self.y)
        self.assertIn('&audience=https://gettarka.com/lists', self.y)
        self.assertIn('::add-mask::$token', self.y)
        self.assertEqual(set(re.findall(r'secrets\.(\w+)', self.y)), {'TARK_LISTS_SIGNING_KEY'})

    def test_workflow_builds_and_publishes_both_platforms(self):
        self.assertIn('bundle.py build --out out/android --platform android', self.y)
        self.assertIn('bundle.py build --out out/desktop --platform desktop', self.y)
        self.assertIn('for platform in android desktop; do\n            put ', self.y)

    def test_workflow_uploads_each_zip_before_its_index(self):
        zip_up = self.y.index('put out/$platform/lists-*.zip $platform')
        index_up = self.y.index('put out/$platform/latest.json $platform')
        self.assertLess(zip_up, index_up)

    def test_a_refused_upload_stops_the_run(self):
        """The publish step itself, with a stand-in curl that refuses zips."""
        step = self.y[self.y.index('      - name: Publish\n'):].split('        run: |\n', 1)[1]
        script = textwrap.dedent(step)
        with tempfile.TemporaryDirectory() as tmp:
            for platform in ('android', 'desktop'):
                os.makedirs(f'{tmp}/out/{platform}')
                for name in ('lists-00000001.zip', 'latest.json'):
                    open(f'{tmp}/out/{platform}/{name}', 'w').close()
            for refuse, want in ((False, 4), (True, 1)):
                os.makedirs(f'{tmp}/bin', exist_ok=True)
                with open(f'{tmp}/bin/curl', 'w') as f:
                    f.write('#!/bin/bash\nurl=${@: -1}\n'
                            '[[ $url == *audience=* ]] && { echo \'{"value":"t"}\'; exit 0; }\n'
                            f'echo "$url" >> {tmp}/log\n'
                            + ('[[ $url == *.zip ]] && exit 22\n' if refuse else '') + 'exit 0\n')
                os.chmod(f'{tmp}/bin/curl', 0o755)
                open(f'{tmp}/log', 'w').close()
                # GitHub runs steps with bash -e.
                run = subprocess.run(['bash', '-e', '-c', script], cwd=tmp, capture_output=True, text=True,
                                     env=dict(os.environ, PATH=f'{tmp}/bin:' + os.environ['PATH'],
                                              ACTIONS_ID_TOKEN_REQUEST_TOKEN='x', ACTIONS_ID_TOKEN_REQUEST_URL='u'))
                self.assertEqual(run.returncode != 0, refuse, run.stderr)
                self.assertEqual(len(open(f'{tmp}/log').read().split()), want)


class TestPublicKey(unittest.TestCase):
    def test_public_key_is_32_bytes_hex(self):
        key = (ADBLOCK / 'lists_pubkey.txt').read_text().strip()
        self.assertEqual(len(bytes.fromhex(key)), 32)


class TestWorkflowHardening(unittest.TestCase):
    """The workflow holds the list-signing key in a public repo."""

    def setUp(self):
        self.y = WORKFLOW.read_text()

    def test_every_action_is_pinned_to_a_commit(self):
        uses = re.findall(r'uses:\s*(\S+)', self.y)
        self.assertTrue(uses)
        for u in uses:
            self.assertRegex(u, r'^[\w.-]+/[\w.-]+@[0-9a-f]{40}$', u)

    def test_checkout_leaves_no_token_behind(self):
        self.assertIn('persist-credentials: false', self.y)

    def test_the_key_is_never_echoed(self):
        self.assertNotIn('set -x', self.y)
        self.assertNotIn('echo "$TARK_LISTS_SIGNING_KEY"', self.y)


class TestKeyOnlyOnMain(unittest.TestCase):
    """The signing key and AWS are reachable only from main (the user,
    2026-10-21): the job runs in the "lists" environment, which only main may
    use and which holds the key; changes to the publishing path need the
    code owner's review."""

    def test_the_job_runs_in_the_lists_environment(self):
        self.assertIn('\n    environment: lists\n', WORKFLOW.read_text())

    def test_the_publishing_path_has_a_code_owner(self):
        owners = (ADBLOCK.parents[1] / '.github' / 'CODEOWNERS').read_text().splitlines()
        rules = {l.split()[0]: l.split()[1:] for l in owners if l.strip() and not l.startswith('#')}
        for path in ('/.github/', '/android/adblock/'):
            self.assertEqual(rules.get(path), ['@soorajpandey'], path)


class TestBundleNames(unittest.TestCase):
    """A bundle's file name is never reused (found 2026-10-21: two runs on one
    day wrote two different lists-YYYYMMDD.zip, and the CDN, which keeps a
    zip for a year, served the first beside the second's index). Names stay
    lists-<8 digits>.zip: every installed Tark accepts only that shape
    (ValidBundleFileName in tark_adblock_bundle.cc)."""

    def at(self, text):
        import datetime
        return datetime.datetime.fromisoformat(text.replace('Z', '+00:00'))

    def test_names_count_minutes_since_2026(self):
        self.assertEqual(bundle.bundle_file_name(self.at('2026-01-01T00:00:00Z')), 'lists-00000000.zip')
        self.assertEqual(bundle.bundle_file_name(self.at('2026-10-21T02:30:59Z')), 'lists-00422070.zip')

    def test_runs_a_minute_apart_get_different_names(self):
        self.assertNotEqual(bundle.bundle_file_name(self.at('2026-10-20T21:07:00Z')),
                            bundle.bundle_file_name(self.at('2026-10-20T21:08:00Z')))

    def test_names_fit_what_installed_phones_accept(self):
        import re
        for when in ('2026-10-21T02:30:00Z', '2099-12-31T23:59:00Z', '2216-01-01T00:00:00Z'):
            self.assertRegex(bundle.bundle_file_name(self.at(when)), r'^lists-[0-9]{8}\.zip$', when)

    def test_build_names_its_zip_so(self):
        import inspect
        self.assertIn('bundle_file_name(now)', inspect.getsource(bundle.build))

    def test_the_zip_is_never_written_over(self):
        # gettarka.com's receiver stores a zip only under a new name and answers
        # 412 otherwise (gettarka-site, ops/lists-publisher); --fail-with-body
        # turns that into a failed run, before the index moves.
        y = WORKFLOW.read_text()
        self.assertIn('--fail-with-body -X PUT', y)
        self.assertIn('https://gettarka-lists-publisher.gentle-breeze-46b1.workers.dev/lists/', y)


class TestUboPin(unittest.TestCase):
    """uBlock Origin's code runs while bundling (scriptlets.mjs imports it):
    only a version reviewed into the repository, with the tarball's sha256,
    never whatever release is newest (security review, 2026-10-21)."""

    def tarball(self, tag='1.75.0'):
        import tarfile
        buf = io.BytesIO()
        with tarfile.open(fileobj=buf, mode='w:gz') as t:
            data = b'{}'
            info = tarfile.TarInfo(f'uBlock-{tag}/assets/assets.json')
            info.size = len(data)
            t.addfile(info, io.BytesIO(data))
        return buf.getvalue()

    def test_the_pin_is_in_the_repository(self):
        pin = json.loads((ADBLOCK / 'ubo.json').read_text())
        self.assertEqual(set(pin), {'tag', 'sha256'})
        self.assertRegex(pin['tag'], r'^[0-9]+\.[0-9]+\.[0-9]+$')
        self.assertRegex(pin['sha256'], r'^[0-9a-f]{64}$')
        self.assertEqual(bundle.ubo_pin(), pin)

    def test_never_the_newest_release(self):
        import inspect
        self.assertFalse(hasattr(bundle, '_latest_ubo_tag'))
        self.assertNotIn('releases/latest', inspect.getsource(bundle))
        self.assertNotIn('ubo_tag', inspect.signature(bundle.build).parameters)

    def test_the_pinned_tarball_is_unpacked(self):
        import tempfile
        data = self.tarball()
        pin = {'tag': '1.75.0', 'sha256': hashlib.sha256(data).hexdigest()}
        urls = []
        with tempfile.TemporaryDirectory() as tmp:
            src = bundle._ubo_source(pin, tmp, fetch=lambda url: urls.append(url) or data)
            self.assertTrue((src / 'assets' / 'assets.json').is_file())
        self.assertEqual(urls, ['https://codeload.github.com/gorhill/uBlock/tar.gz/refs/tags/1.75.0'])

    def test_a_tarball_with_another_hash_is_refused_before_unpacking(self):
        import tempfile
        pin = {'tag': '1.75.0', 'sha256': '0' * 64}
        with tempfile.TemporaryDirectory() as tmp:
            with self.assertRaisesRegex(ValueError, 'not the pinned'):
                bundle._ubo_source(pin, tmp, fetch=lambda url: self.tarball())
            self.assertEqual(list(pathlib.Path(tmp).iterdir()), [])

    def test_pinning_a_new_release_prints_its_hash(self):
        data = self.tarball('1.76.0')
        self.assertEqual(bundle.pin_ubo('1.76.0', fetch=lambda url: data),
                         {'tag': '1.76.0', 'sha256': hashlib.sha256(data).hexdigest()})


class TestUntrustedBuild(unittest.TestCase):
    """The bundling runs third-party code, so it runs where there is nothing
    to steal: a job with no environment, no secrets and no id-token, whose
    only output is the zip. The job that signs and publishes runs nothing
    from it (security review, 2026-10-21)."""

    def setUp(self):
        y = WORKFLOW.read_text()
        # Comments explain the jobs; only what the workflow says counts.
        self.top = '\n'.join(l for l in y[:y.index('\njobs:\n')].splitlines() if not l.startswith('#'))
        self.build = y[y.index('\n  build:\n'):y.index('\n  publish:\n')]
        self.publish = y[y.index('\n  publish:\n'):]

    def test_nothing_but_reading_the_repository_by_default(self):
        self.assertIn('\npermissions:\n  contents: read\n', self.top)
        self.assertNotIn('id-token', self.top)

    def test_the_build_job_has_nothing_to_steal(self):
        for word in ('secrets.', 'id-token', 'environment:', 'role-to-assume', 'TARK_LISTS_SIGNING_KEY'):
            self.assertNotIn(word, self.build)
        self.assertIn('    permissions:\n      contents: read\n', self.build)
        self.assertIn('bundle.py build --out out', self.build)
        self.assertIn('actions/upload-artifact@', self.build)
        self.assertIn('retention-days: 1', self.build)

    def test_the_publish_job_runs_no_third_party_code(self):
        self.assertIn('    needs: build\n', self.publish)
        self.assertIn('    environment: lists\n', self.publish)
        self.assertIn('      id-token: write\n', self.publish)
        for word in ('bundle.py build', 'node ', 'scriptlets', 'npm', 'pip install'):
            self.assertNotIn(word, self.publish)
        self.assertIn('actions/download-artifact@', self.publish)

    def test_the_publish_job_takes_one_well_named_zip_and_checks_it_before_signing(self):
        p = self.publish
        self.assertIn('lists-[0-9]{8}\\.zip$', p)
        self.assertLess(p.index('actions/download-artifact@'), p.index('lists-[0-9]{8}'))
        self.assertLess(p.index('lists-[0-9]{8}'), p.index('listtool/target/release/listtool check'))
        self.assertLess(p.index('listtool/target/release/listtool check'), p.index('bundle.py sign'))
        # Its list tool is its own, built from this checkout's lock file.
        self.assertIn('cargo build --release --locked', p)


if __name__ == '__main__':
    unittest.main()
