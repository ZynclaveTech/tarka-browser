#!/bin/bash
# Publishes Tark for Android's live caption models to
# https://gettarka.com/models/android/v1/<sha256>.bin (Phase 1), the URLs every
# APK pins (android/captions/files.json, compiled in as model_files.inc).
#
#   android/captions/publish.sh [--dry-run] [--unit UNIT]... MODELS_DIR
#
# MODELS_DIR is android/captions/models.py build's output (with --unit, only
# those units' folders are needed and published). Like
# utils/publish_caption_models.sh (the Mac's):
# 1. Checks every file in MODELS_DIR against files.json (size and sha256);
#    stops on any difference.
# 2. Uploads each file once, immutable, named by its sha256, with the sha256
#    as metadata. A key already there with another hash stops the run.
# 3. Reads every file back through gettarka.com and compares its sha256.
# gettarka-site/publish.sh leaves models/ alone (--delete excludes it).
set -euo pipefail

BUCKET=gettarka-site   # gettarka-site/publish.sh
PREFIX=models/android/v1
BASE=https://gettarka.com/$PREFIX
here=$(cd "$(dirname "$0")" && pwd)

dry=0
units=()
while [[ ${1:-} == --* ]]; do
  case $1 in
    --dry-run) dry=1; shift ;;
    --unit) units+=("${2:?--unit needs a unit}"); shift 2 ;;
    *) echo "unknown option $1" >&2; exit 1 ;;
  esac
done
models=${1:?usage: publish.sh [--dry-run] [--unit UNIT]... MODELS_DIR}

# "<file> <sha256> <size>" for each pinned file (of the chosen units), after
# checking MODELS_DIR.
rows=$(python3 - "$here/files.json" "$models" ${units[@]+"${units[@]}"} <<'PY'
import hashlib, json, pathlib, sys
table = json.loads(pathlib.Path(sys.argv[1]).read_text())
models = pathlib.Path(sys.argv[2])
units = set(sys.argv[3:])
unknown = units - {f['unit'] for f in table.values()}
if unknown:
    sys.exit(f'not in files.json: {sorted(unknown)}')
bad = 0
for name, f in sorted(table.items()):
    if units and f['unit'] not in units:
        continue
    path = models / name
    data = path.read_bytes() if path.exists() else b''
    if len(data) != f['size'] or hashlib.sha256(data).hexdigest() != f['sha256']:
        print(f'{name}: not the pinned file', file=sys.stderr)
        bad = 1
    print(name, f['sha256'], f['size'])
sys.exit(bad)
PY
)
[[ -n $rows ]] || { echo "no files" >&2; exit 1; }

# gettarka.com is the Cloudflare R2 bucket gettarka-site; its key is the file
# gettarka-site/ops/save-r2-key.sh writes. R2 speaks S3: same aws tool,
# Cloudflare's address.
r2_env() {
  # shellcheck disable=SC1090
  source "${GETTARKA_R2_ENV:-$HOME/.config/r2/gettarka.env}"
  unset AWS_PROFILE AWS_SESSION_TOKEN
  export AWS_ACCESS_KEY_ID=$R2_ACCESS_KEY_ID AWS_SECRET_ACCESS_KEY=$R2_SECRET_ACCESS_KEY
  export AWS_ENDPOINT_URL=$R2_ENDPOINT AWS_DEFAULT_REGION=auto AWS_REGION=auto
  export AWS_REQUEST_CHECKSUM_CALCULATION=when_required AWS_RESPONSE_CHECKSUM_VALIDATION=when_required
  # A key that does not work stops here: later, a failed head-object means
  # "not there yet".
  aws s3api list-objects-v2 --bucket "$BUCKET" --max-keys 1 >/dev/null
}
if (( ! dry )); then r2_env; fi

while read -r name sha size; do
  cmd=(aws s3 cp "$models/$name" "s3://$BUCKET/$PREFIX/$sha.bin"
       --content-type application/octet-stream
       --cache-control "public, max-age=31536000, immutable"
       --metadata "sha256=$sha")
  if (( dry )); then echo "${cmd[*]}"; continue; fi
  there=$(aws s3api head-object --bucket $BUCKET --key "$PREFIX/$sha.bin" \
            --query Metadata.sha256 --output text 2>/dev/null || true)
  if [[ $there == "$sha" ]]; then echo "already there: $name"; continue; fi
  if [[ $there == None ]]; then
    echo "$PREFIX/$sha.bin is published without its sha256 metadata; check it by hand" >&2
    exit 1
  fi
  if [[ -n $there ]]; then
    echo "$PREFIX/$sha.bin is already published with another hash ($there)" >&2
    exit 1
  fi
  "${cmd[@]}" --only-show-errors
  echo "uploaded $name"
done <<< "$rows"

bad=0
while read -r name sha size; do
  if (( dry )); then echo "verify $BASE/$sha.bin ($name)"; continue; fi
  got=$(curl -sf --retry 5 --retry-all-errors "$BASE/$sha.bin" | shasum -a 256 | cut -d' ' -f1)
  if [[ $got == "$sha" ]]; then echo "ok $name"; else echo "MISMATCH $name: $got" >&2; bad=1; fi
done <<< "$rows"
exit $bad
