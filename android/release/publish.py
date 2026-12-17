#!/usr/bin/env python3
# Copyright 2026 The Tark Authors
# Use of this source code is governed by a BSD-style license that can be
# found in the LICENSE file.
"""Publishes a signed Tark for Android APK on gettarka.com (A5).

    publish.py APK [--for-real]

Writes the index the app's daily update check reads
(gettarka.com/android/v1/latest.json, chrome/browser/tark_update) next to the
APK, as latest.json, and prints the two steps, in order:
  1. the APK, under a name no earlier release had, never over an existing
     one (--if-none-match), cached for a year;
  2. the index, cached for five minutes.
gettarka.com is the Cloudflare R2 bucket gettarka-site, which speaks S3: the
aws tool is given Cloudflare's address and the key in ~/.config/r2/gettarka.env
(gettarka-site/ops/save-r2-key.sh writes it).
With --for-real it runs them: a production change, only with the user's OK.
It refuses an APK not signed by Tark's release key (cert_sha256.txt), one
that is not com.gettarka.tarka, and a version code not newer than the one
gettarka.com offers now. A run that stopped after step 1 can be run again:
when the bucket already holds this very APK (its ETag is the file's MD5), step 1 is
skipped and the index may already show this version; a different file under
the same name is refused.
"""

import argparse
import functools
import hashlib
import json
import os
import pathlib
import re
import subprocess
import sys
import urllib.error
import urllib.request

HERE = pathlib.Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import sign  # noqa: E402

APK_PREFIX = 'https://gettarka.com/android/v1/'
BUCKET = 'gettarka-site'
R2_ENV = pathlib.Path('~/.config/r2/gettarka.env')
PACKAGE = 'com.gettarka.tarka'
CERT_FILE = HERE / 'cert_sha256.txt'


def index_for(apk, version_name, version_code):
    if not sign._VERSION_NAME.fullmatch(version_name):
        raise ValueError(f'{version_name!r} is not a Tark version name')
    data = pathlib.Path(apk).read_bytes()
    return {
        'version_code': int(version_code),
        'version_name': version_name,
        'url': f'{APK_PREFIX}tark-{version_name}.apk',
        'size': len(data),
        'sha256': hashlib.sha256(data).hexdigest(),
    }


def _apk_cert(apk):
    out = subprocess.run([sign._build_tool('apksigner'), 'verify', '--print-certs', str(apk)],
                         capture_output=True, text=True, check=True).stdout
    return re.findall(r'certificate SHA-256 digest: ([0-9a-f]{64})', out)


def live_code(url=APK_PREFIX + 'latest.json'):
    """The version code gettarka.com offers now, or 0 when there is no index yet."""
    try:
        # Cloudflare refuses Python's own User-Agent (403), which must never
        # read as "no index yet": only a 404 does.
        request = urllib.request.Request(url, headers={'User-Agent': 'Tark-publish/1 (+https://gettarka.com)'})
        with urllib.request.urlopen(request, timeout=30) as response:
            return int(json.load(response)['version_code'])
    except urllib.error.HTTPError as e:
        if e.code == 404:
            return 0
        raise


def r2_environ(path=None, environ=os.environ):
    """ENVIRON for the aws tool to reach R2, and only R2, with the key in PATH."""
    path = pathlib.Path(path or environ.get('GETTARKA_R2_ENV') or R2_ENV).expanduser()
    key = dict(line.split('=', 1) for line in path.read_text().split())
    env = {k: v for k, v in environ.items() if k not in ('AWS_PROFILE', 'AWS_SESSION_TOKEN')}
    env.update(AWS_ACCESS_KEY_ID=key['R2_ACCESS_KEY_ID'], AWS_SECRET_ACCESS_KEY=key['R2_SECRET_ACCESS_KEY'],
               AWS_ENDPOINT_URL=key['R2_ENDPOINT'], AWS_DEFAULT_REGION='auto', AWS_REGION='auto',
               AWS_REQUEST_CHECKSUM_CALCULATION='when_required', AWS_RESPONSE_CHECKSUM_VALIDATION='when_required')
    return env


def _uploaded(apk, key, bucket, run):
    """True when the bucket holds this very APK under KEY, False when nothing is
    there; a different file there is an error."""
    head = run(['aws', 's3api', 'head-object', '--bucket', bucket, '--key', key],
               capture_output=True, text=True)
    if head.returncode != 0:
        if 'Not Found' in head.stderr or '(404)' in head.stderr:
            return False
        raise RuntimeError(f'head-object {key} failed: {head.stderr.strip()}')
    etag = json.loads(head.stdout)['ETag'].strip('"')
    if etag != hashlib.md5(pathlib.Path(apk).read_bytes()).hexdigest():
        raise ValueError(f'{key} on gettarka.com differs from {apk}; a release is never replaced')
    return True


def publish(apk, index, bucket=BUCKET, cert_file=CERT_FILE, live_code=0, dry_run=True, run=subprocess.run):
    sign.refuse_staging(apk)
    want = pathlib.Path(cert_file).read_text().strip()
    if _apk_cert(apk) != [want]:
        raise ValueError(f'{apk} is not signed by the release certificate alone ({want})')
    name = index['url'][len(APK_PREFIX):]
    uploaded = False if dry_run else _uploaded(apk, f'android/v1/{name}', bucket, run)
    # Resuming this release, the live index may already name it.
    if index['version_code'] < live_code or (index['version_code'] == live_code and not uploaded):
        raise ValueError(f"version code {index['version_code']} is not newer than the live {live_code}")
    index_file = pathlib.Path(apk).with_name('latest.json')
    index_file.write_text(json.dumps(index, indent=1) + '\n')
    commands = _commands(apk, name, index_file, bucket)
    if not dry_run:
        for command in commands[1:] if uploaded else commands:
            run(command, check=True)
    return commands


def _commands(apk, name, index_file, bucket):
    return [
        ['aws', 's3api', 'put-object', '--bucket', bucket, '--key', f'android/v1/{name}', '--body', str(apk),
         '--if-none-match', '*', '--content-type', 'application/vnd.android.package-archive',
         '--cache-control', 'public, max-age=31536000, immutable'],
        ['aws', 's3', 'cp', str(index_file), f's3://{bucket}/android/v1/latest.json',
         '--content-type', 'application/json', '--cache-control', 'public, max-age=300'],
    ]


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument('apk')
    parser.add_argument('--for-real', action='store_true')
    args = parser.parse_args(argv)
    package, code, name = sign._badging(args.apk)
    if package != PACKAGE:
        raise ValueError(f'{args.apk} is {package}, not {PACKAGE}')
    index = index_for(args.apk, name, code)
    run = subprocess.run
    if args.for_real:
        run = functools.partial(subprocess.run, env=r2_environ())
    for command in publish(args.apk, index, live_code=live_code(), dry_run=not args.for_real, run=run):
        print(' '.join(command))
    print(json.dumps(index, indent=1))
    return 0


if __name__ == '__main__':
    sys.exit(main())
