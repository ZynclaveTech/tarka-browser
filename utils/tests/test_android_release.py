"""A5: Tark for Android's release identity (android/release/version.py):
version name <chromium>-r<revision>, version code BUILD*100000 + PATCH*100 +
revision, so a later Chromium is always higher and Tark's own revisions of
one Chromium count up within it."""
import json
import pathlib
import subprocess
import sys
import tempfile
import unittest
import unittest.mock

REPO = pathlib.Path(__file__).resolve().parents[2]
sys.path.insert(0, str(REPO / 'android' / 'release'))
import version  # noqa: E402


class TestVersion(unittest.TestCase):
    def test_version_code_and_name(self):
        self.assertEqual(version.version_code('155.0.8059.39', 1), 805903901)
        self.assertEqual(version.version_name('155.0.8059.39', 1), '155.0.8059.39-r1')
        for bad in (0, 100):
            with self.assertRaises(ValueError):
                version.version_code('155.0.8059.39', bad)

    def test_later_chromium_always_higher(self):
        self.assertGreater(version.version_code('155.0.8060.1', 1),
                           version.version_code('155.0.8059.99', 99))

    def test_patch_numbers_fit(self):
        with self.assertRaises(ValueError):
            version.version_code('155.0.8059.1000', 1)

    def test_command_line_reads_the_repo(self):
        out = subprocess.run([sys.executable, str(REPO / 'android' / 'release' / 'version.py'), str(REPO)],
                             capture_output=True, text=True, check=True).stdout.split()
        chromium = (REPO / 'ungoogled-chromium' / 'chromium_version.txt').read_text().strip()
        revision = json.loads((REPO / 'android' / 'release.json').read_text())['revision']
        self.assertEqual(out, [version.version_name(chromium, revision),
                               str(version.version_code(chromium, revision))])


SDK = pathlib.Path.home() / 'Library' / 'Android' / 'sdk'
BUILD_TOOLS = sorted((SDK / 'build-tools').glob('*'))[-1] if (SDK / 'build-tools').exists() else None
PLATFORM = sorted((SDK / 'platforms').glob('android-*'))[-1] if (SDK / 'platforms').exists() else None


def tools_missing():
    import shutil
    if not (BUILD_TOOLS and PLATFORM and shutil.which('keytool') and shutil.which('jarsigner')):
        return 'needs the Android SDK (aapt2, apksigner) and a JDK (keytool, jarsigner)'
    return None


@unittest.skipIf(tools_missing(), tools_missing() or '')
class TestSigning(unittest.TestCase):
    """A5 Task 2: the release key is made and used on the Mac only; the
    build machine's APK and bundle (signed with Chromium's debug key) are
    signed again with it."""

    @classmethod
    def setUpClass(cls):
        import tempfile
        sys.path.insert(0, str(REPO / 'android' / 'release'))
        import sign
        cls.sign = sign
        cls.tmp = pathlib.Path(tempfile.mkdtemp())
        cls.home = cls.tmp / 'home'
        cls.home.mkdir()
        cls.keygen = subprocess.run(['bash', str(REPO / 'android' / 'release' / 'keygen.sh'), 'Test Org'],
                                    capture_output=True, text=True, env={**__import__('os').environ, 'HOME': str(cls.home)})
        cls.keystore = cls.home / '.config' / 'tark' / 'android-release.p12'
        cls.passfile = cls.home / '.config' / 'tark' / 'android-release.pass'
        # A second key stands in for Chromium's debug key.
        cls.old = cls.tmp / 'old.p12'
        subprocess.run(['keytool', '-genkeypair', '-keyalg', 'RSA', '-keysize', '2048', '-alias', 'old',
                        '-storetype', 'PKCS12', '-keystore', str(cls.old), '-storepass', 'oldpass',
                        '-dname', 'CN=Old', '-validity', '1'], check=True, capture_output=True)
        cls.apk, cls.aab = cls.fixtures(805903901)

    @classmethod
    def fixtures(cls, code, name='155.0.8059.39-r1', tag=''):
        """An APK and an app bundle with this version, both signed with the
        old key, as the build machine's are."""
        import zipfile
        d = cls.tmp / f'fx{code}{tag}'
        d.mkdir()
        (d / 'AndroidManifest.xml').write_text(
            '<manifest xmlns:android="http://schemas.android.com/apk/res/android" package="com.gettarka.tarka" '
            f'android:versionCode="{code}" android:versionName="{name}"><application/></manifest>')
        aapt2 = str(BUILD_TOOLS / 'aapt2')
        jar = str(PLATFORM / 'android.jar')
        subprocess.run([aapt2, 'link', '-o', str(d / 'u.apk'), '--manifest', str(d / 'AndroidManifest.xml'),
                        '-I', jar], check=True)
        subprocess.run([str(BUILD_TOOLS / 'apksigner'), 'sign', '--ks', str(cls.old), '--ks-pass', 'pass:oldpass',
                        '--out', str(d / 'ChromePublic.apk'), str(d / 'u.apk')], check=True)
        subprocess.run([aapt2, 'link', '--proto-format', '-o', str(d / 'p.apk'), '--manifest',
                        str(d / 'AndroidManifest.xml'), '-I', jar], check=True)
        with zipfile.ZipFile(d / 'p.apk') as p, zipfile.ZipFile(d / 'ChromePublic.aab', 'w') as b:
            b.writestr('BundleConfig.pb', b'')
            b.writestr('base/manifest/AndroidManifest.xml', p.read('AndroidManifest.xml'))
            b.writestr('base/resources.pb', p.read('resources.pb'))
        subprocess.run(['jarsigner', '-keystore', str(cls.old), '-storepass', 'oldpass',
                        str(d / 'ChromePublic.aab'), 'old'], check=True, capture_output=True)
        return d / 'ChromePublic.apk', d / 'ChromePublic.aab'

    def fingerprint(self):
        out = subprocess.run(['keytool', '-list', '-v', '-keystore', str(self.keystore),
                              '-storepass:file', str(self.passfile)], capture_output=True, text=True,
                             check=True).stdout
        return next(l.split(':', 1)[1].strip() for l in out.splitlines()
                    if l.strip().startswith('SHA256:')).replace(':', '').lower()

    def test_keygen_makes_a_private_key_and_prints_only_its_fingerprint(self):
        self.assertEqual(self.keygen.returncode, 0, self.keygen.stderr)
        for f in (self.keystore, self.passfile):
            self.assertEqual(f.stat().st_mode & 0o777, 0o600, f)
        self.assertIn(self.fingerprint().upper()[:16], self.keygen.stdout.replace(':', '').upper())
        self.assertNotIn(self.passfile.read_text().strip(), self.keygen.stdout + self.keygen.stderr)

    def test_keygen_refuses_to_overwrite(self):
        again = subprocess.run(['bash', str(REPO / 'android' / 'release' / 'keygen.sh'), 'Test Org'],
                               capture_output=True, text=True,
                               env={**__import__('os').environ, 'HOME': str(self.home)})
        self.assertNotEqual(again.returncode, 0)
        self.assertIn('exists', again.stderr)

    def test_sign_apk_with_own_key(self):
        out = self.tmp / 'signed.apk'
        cert = self.sign.sign_apk(self.apk, out, self.keystore, self.passfile)
        self.assertEqual(cert, self.fingerprint())
        listed = subprocess.run([str(BUILD_TOOLS / 'apksigner'), 'verify', '--print-certs', str(out)],
                                capture_output=True, text=True, check=True).stdout
        self.assertEqual(listed.count('certificate SHA-256 digest'), 1)

    def test_sign_aab_replaces_the_old_signature(self):
        out = self.tmp / 'signed.aab'
        cert = self.sign.sign_aab(self.aab, out, self.keystore, self.passfile)
        self.assertEqual(cert, self.fingerprint())
        import zipfile
        names = zipfile.ZipFile(out).namelist()
        self.assertFalse([n for n in names if n.upper().startswith('META-INF/OLD.')], names)
        self.assertTrue([n for n in names if n.upper().startswith('META-INF/TARK.')], names)

    def test_release_names_both_files_and_returns_the_hashes(self):
        outdir = self.tmp / 'release'
        result = self.sign.release(self.apk, self.aab, outdir, self.keystore, self.passfile)
        self.assertEqual(sorted(p.name for p in outdir.iterdir()),
                         ['tark-155.0.8059.39-r1.aab', 'tark-155.0.8059.39-r1.apk'])
        import hashlib
        self.assertEqual(result['apk_sha256'],
                         hashlib.sha256((outdir / 'tark-155.0.8059.39-r1.apk').read_bytes()).hexdigest())
        self.assertEqual(result['cert_sha256'], self.fingerprint())
        self.assertEqual((result['version_name'], result['version_code']), ('155.0.8059.39-r1', 805903901))

    def test_a_failed_check_leaves_nothing_and_a_rerun_works(self):
        # The APK signs, then the bundle's check fails: nothing may stay in
        # OUTDIR, or every rerun would refuse ("never overwritten").
        outdir = self.tmp / 'failed'
        real = self.sign.sign_aab

        def failing(*args, **kwargs):
            real(*args, **kwargs)
            raise ValueError('bundle check failed')
        self.sign.sign_aab = failing
        try:
            with self.assertRaisesRegex(ValueError, 'bundle check failed'):
                self.sign.release(self.apk, self.aab, outdir, self.keystore, self.passfile)
        finally:
            self.sign.sign_aab = real
        self.assertEqual(list(outdir.iterdir()), [])
        self.sign.release(self.apk, self.aab, outdir, self.keystore, self.passfile)
        self.assertEqual(sorted(p.name for p in outdir.iterdir()),
                         ['tark-155.0.8059.39-r1.aab', 'tark-155.0.8059.39-r1.apk'])

    def test_mismatched_versions_refused(self):
        _, other_aab = self.fixtures(805903902, '155.0.8059.39-r2', tag='b')
        with self.assertRaisesRegex(ValueError, 'version'):
            self.sign.release(self.apk, other_aab, self.tmp / 'mismatch', self.keystore, self.passfile)


class TestBuildToolsVersion(unittest.TestCase):
    """The newest build-tools by version, not by string: "9.0.0" sorts after
    "36.0.0" as text, and a release candidate is older than its release."""

    def test_newest_by_version(self):
        import tempfile
        sys.path.insert(0, str(REPO / 'android' / 'release'))
        import sign
        with tempfile.TemporaryDirectory() as tmp:
            for v in ('9.0.0', '36.0.0-rc1', '35.0.1', '36.0.0'):
                (pathlib.Path(tmp) / 'build-tools' / v).mkdir(parents=True)
            old = sign.SDK
            sign.SDK = pathlib.Path(tmp)
            try:
                self.assertEqual(pathlib.Path(sign._build_tool('aapt2')).parent.name, '36.0.0')
            finally:
                sign.SDK = old


@unittest.skipIf(tools_missing(), tools_missing() or '')
class TestSigningRefusesStrangeNames(TestSigning):
    """The output names come from the APK's own version name: only Tark's
    shape (<chromium>-r<revision>) is used, and nothing is overwritten."""

    def test_a_version_name_with_a_path_is_refused(self):
        apk, aab = self.fixtures(805903903, '../../evil', tag='c')
        with self.assertRaisesRegex(ValueError, 'version name'):
            self.sign.release(apk, aab, self.tmp / 'strange', self.keystore, self.passfile)
        self.assertFalse((self.tmp / 'evil.apk').exists())

    def test_an_existing_release_is_not_overwritten(self):
        outdir = self.tmp / 'twice'
        self.sign.release(self.apk, self.aab, outdir, self.keystore, self.passfile)
        with self.assertRaisesRegex(ValueError, 'exists'):
            self.sign.release(self.apk, self.aab, outdir, self.keystore, self.passfile)


@unittest.skipIf(tools_missing(), tools_missing() or '')
class TestPublish(TestSigning):
    """A5 Task 4: the direct APK and its index on gettarka.com/android/v1/,
    in the format the app's update check reads (ParseIndex)."""

    def signed(self):
        sys.path.insert(0, str(REPO / 'android' / 'release'))
        out = self.tmp / f'pub-{self._testMethodName}'
        r = self.sign.release(self.apk, self.aab, out, self.keystore, self.passfile)
        cert_file = self.tmp / f'cert-{self._testMethodName}.txt'
        cert_file.write_text(r['cert_sha256'] + '\n')
        return out / f"tark-{r['version_name']}.apk", r, cert_file

    def test_index_matches_the_apps_format(self):
        import publish
        apk, r, _ = self.signed()
        index = publish.index_for(apk, r['version_name'], r['version_code'])
        self.assertEqual(set(index), {'version_code', 'version_name', 'url', 'size', 'sha256'})
        self.assertEqual(index['url'], 'https://gettarka.com/android/v1/tark-155.0.8059.39-r1.apk')
        self.assertEqual(index['size'], apk.stat().st_size)
        import hashlib
        self.assertEqual(index['sha256'], hashlib.sha256(apk.read_bytes()).hexdigest())
        # The app's own rules (update_index.h) agree on the prefix and the cap.
        h = (REPO / 'android' / 'patches' / 'update-check.patch').read_text()
        self.assertIn(f'+inline constexpr char kApkPrefix[] = "{publish.APK_PREFIX}";', h)
        self.assertLess(len(publish.json.dumps(index)), 64 * 1024)

    def test_publish_dry_run_order(self):
        import publish
        apk, r, cert_file = self.signed()
        index = publish.index_for(apk, r['version_name'], r['version_code'])
        commands = publish.publish(apk, index, cert_file=cert_file, dry_run=True)
        joined = [' '.join(map(str, c)) for c in commands]
        self.assertEqual(len(joined), 2, joined)
        self.assertIn('s3api put-object', joined[0])
        self.assertIn('--key android/v1/tark-155.0.8059.39-r1.apk', joined[0])
        self.assertIn("--if-none-match *", joined[0])
        self.assertIn('immutable', joined[0])
        self.assertIn('application/vnd.android.package-archive', joined[0])
        self.assertIn('android/v1/latest.json', joined[1])
        self.assertIn('max-age=300', joined[1])

    def test_only_a_404_means_no_release_yet(self):
        import publish
        seen = []

        def answer(code):
            def urlopen(request, timeout):
                seen.append(request.get_header('User-agent'))
                raise publish.urllib.error.HTTPError(request.full_url, code, '', {}, None)
            return urlopen
        with unittest.mock.patch.object(publish.urllib.request, 'urlopen', answer(404)):
            self.assertEqual(publish.live_code(), 0)
        with unittest.mock.patch.object(publish.urllib.request, 'urlopen', answer(403)):
            with self.assertRaises(publish.urllib.error.HTTPError):
                publish.live_code()
        self.assertTrue(all(ua.startswith('Tark-publish/') for ua in seen))

    def test_publishing_reaches_cloudflare_and_never_aws(self):
        import publish
        with tempfile.TemporaryDirectory() as tmp:
            key = pathlib.Path(tmp) / 'gettarka.env'
            key.write_text('R2_ACCESS_KEY_ID=id\nR2_SECRET_ACCESS_KEY=secret\nR2_ENDPOINT=https://r2.example\n')
            env = publish.r2_environ(key, {'PATH': '/bin', 'AWS_PROFILE': 'p', 'AWS_SESSION_TOKEN': 't',
                                           'AWS_ACCESS_KEY_ID': 'aws'})
            self.assertEqual(env['AWS_ENDPOINT_URL'], 'https://r2.example')
            self.assertEqual((env['AWS_ACCESS_KEY_ID'], env['AWS_SECRET_ACCESS_KEY']), ('id', 'secret'))
            self.assertNotIn('AWS_PROFILE', env)
            self.assertNotIn('AWS_SESSION_TOKEN', env)
            with self.assertRaises(FileNotFoundError):
                publish.r2_environ(pathlib.Path(tmp) / 'none', {})

    def test_dry_run_leaves_the_index_to_read(self):
        import publish
        apk, r, cert_file = self.signed()
        index = publish.index_for(apk, r['version_name'], r['version_code'])
        commands = publish.publish(apk, index, cert_file=cert_file, dry_run=True)
        index_file = pathlib.Path(commands[1][3])
        self.assertEqual(json.loads(index_file.read_text()), index)

    def fake_aws(self, remote_etag):
        """A stand-in for subprocess.run: records each command; head-object
        answers with REMOTE_ETAG, or 'Not Found' when it is None."""
        calls = []

        def run(command, **kwargs):
            calls.append(command)
            if 'head-object' in command:
                if remote_etag is None:
                    return subprocess.CompletedProcess(command, 254, '', 'An error occurred (404) when calling '
                                                       'the HeadObject operation: Not Found')
                return subprocess.CompletedProcess(command, 0, json.dumps({'ETag': f'"{remote_etag}"'}), '')
            return subprocess.CompletedProcess(command, 0, '', '')
        return run, calls

    def test_a_new_release_uploads_both(self):
        import publish
        apk, r, cert_file = self.signed()
        index = publish.index_for(apk, r['version_name'], r['version_code'])
        run, calls = self.fake_aws(None)
        publish.publish(apk, index, cert_file=cert_file, live_code=r['version_code'] - 1, dry_run=False, run=run)
        done = [c[1:3] for c in calls if 'head-object' not in c]
        self.assertEqual(done, [['s3api', 'put-object'], ['s3', 'cp']])

    def test_a_rerun_resumes_after_the_apk_is_up(self):
        # Step 1 succeeded and step 2 failed: the same APK is already in the
        # bucket, so a rerun skips it and finishes the index, whether or not the index already shows the new code.
        import hashlib
        import publish
        apk, r, cert_file = self.signed()
        index = publish.index_for(apk, r['version_name'], r['version_code'])
        md5 = hashlib.md5(apk.read_bytes()).hexdigest()
        for live in (r['version_code'] - 1, r['version_code']):
            run, calls = self.fake_aws(md5)
            publish.publish(apk, index, cert_file=cert_file, live_code=live, dry_run=False, run=run)
            done = [c[1:3] for c in calls if 'head-object' not in c]
            self.assertEqual(done, [['s3', 'cp']])

    def test_refuses_a_different_apk_under_the_same_name(self):
        import publish
        apk, r, cert_file = self.signed()
        index = publish.index_for(apk, r['version_name'], r['version_code'])
        run, calls = self.fake_aws('0' * 32)
        with self.assertRaisesRegex(ValueError, 'differs'):
            publish.publish(apk, index, cert_file=cert_file, live_code=r['version_code'] - 1, dry_run=False,
                            run=run)
        self.assertFalse([c for c in calls if 'head-object' not in c])

    def test_refuses_an_index_not_newer_than_the_live_one(self):
        # A lower or equal code would point new direct installs at an older
        # build (the app never offers a downgrade, but the site would).
        import publish
        apk, r, cert_file = self.signed()
        index = publish.index_for(apk, r['version_name'], r['version_code'])
        for live in (r['version_code'], r['version_code'] + 1):
            with self.assertRaisesRegex(ValueError, 'not newer'):
                publish.publish(apk, index, cert_file=cert_file, live_code=live, dry_run=True)
        publish.publish(apk, index, cert_file=cert_file, live_code=r['version_code'] - 1, dry_run=True)

    def test_index_refuses_a_strange_version_name(self):
        import publish
        apk, r, _ = self.signed()
        for name in ('../x', '155.0.8059.39', '155.0.8059.39-r1/../a'):
            with self.assertRaisesRegex(ValueError, 'version name'):
                publish.index_for(apk, name, r['version_code'])

    def test_refuses_a_foreign_certificate(self):
        import publish
        apk, r, cert_file = self.signed()
        cert_file.write_text('00' * 32 + '\n')
        index = publish.index_for(apk, r['version_name'], r['version_code'])
        with self.assertRaisesRegex(ValueError, 'certificate'):
            publish.publish(apk, index, cert_file=cert_file, dry_run=True)


class TestPlayArt(unittest.TestCase):
    """A5 Task 6: the Play listing's icon (512x512) and feature graphic
    (1024x500, no transparency) from the mark, on Tark's paper colour."""

    def test_sizes_and_no_alpha(self):
        import struct
        import tempfile
        sys.path.insert(0, str(REPO / 'android' / 'release'))
        import play_art
        with tempfile.TemporaryDirectory() as tmp:
            out = pathlib.Path(tmp)
            play_art.write(out)
            for name, size in (('icon-512.png', (512, 512)), ('feature-1024x500.png', (1024, 500))):
                data = (out / name).read_bytes()
                self.assertEqual(data[:8], b'\x89PNG\r\n\x1a\n', name)
                width, height, depth, colour = struct.unpack('>IIBB', data[16:26])
                self.assertEqual((width, height), size, name)
                self.assertEqual((depth, colour), (8, 2), f'{name}: 8-bit RGB, no alpha')


class TestStagingGuard(unittest.TestCase):
    """Sign in with Zynclave: an APK or bundle built with --zynclave-staging
    (its dex holds the staging client id) is never signed or published. Needs
    no Android SDK."""
    STAGING = b'1664a81e-6fe5-4eb9-9869-ca0c7a7a04c4'

    def make(self, tmp, name, entries):
        import zipfile
        path = pathlib.Path(tmp) / name
        with zipfile.ZipFile(path, 'w') as z:
            for entry, data in entries.items():
                z.writestr(entry, data)
        return path

    def test_refuses_staging_in_any_dex(self):
        import tempfile
        sys.path.insert(0, str(REPO / 'android' / 'release'))
        import sign
        with tempfile.TemporaryDirectory() as tmp:
            for entries in ({'classes.dex': b'x' + self.STAGING},
                            {'classes.dex': b'x', 'classes3.dex': self.STAGING + b'y'},
                            {'base/dex/classes2.dex': self.STAGING}):
                apk = self.make(tmp, 'a.apk', entries)
                with self.assertRaisesRegex(ValueError, 'staging APK: not publishing'):
                    sign.refuse_staging(apk)
                apk.unlink()

    def test_production_passes_and_other_files_are_ignored(self):
        import tempfile
        sys.path.insert(0, str(REPO / 'android' / 'release'))
        import sign
        with tempfile.TemporaryDirectory() as tmp:
            apk = self.make(tmp, 'p.apk', {'classes.dex': b'production-client-id',
                                           'assets/notes.txt': self.STAGING})
            sign.refuse_staging(apk)

    def test_release_and_publish_refuse_before_any_work(self):
        import tempfile
        sys.path.insert(0, str(REPO / 'android' / 'release'))
        import publish
        import sign
        with tempfile.TemporaryDirectory() as tmp:
            apk = self.make(tmp, 'a.apk', {'classes.dex': self.STAGING})
            aab = self.make(tmp, 'a.aab', {'base/dex/classes.dex': b'x'})
            with self.assertRaisesRegex(ValueError, 'staging APK'):
                sign.release(apk, aab, pathlib.Path(tmp) / 'out')
            self.assertFalse((pathlib.Path(tmp) / 'out').exists())
            with self.assertRaisesRegex(ValueError, 'staging APK'):
                publish.publish(apk, {'url': publish.APK_PREFIX + 'x.apk', 'version_code': 1},
                                cert_file=pathlib.Path(tmp) / 'none.txt')
