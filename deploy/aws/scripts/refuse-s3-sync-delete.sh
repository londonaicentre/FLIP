#!/usr/bin/env bash
#
# Copyright (c) 2026 Guy's and St Thomas' NHS Foundation Trust & King's College London
# Licensed under the Apache License, Version 2.0 (the "License");
# you may not use this file except in compliance with the License.
# You may obtain a copy of the License at
#     http://www.apache.org/licenses/LICENSE-2.0
# Unless required by applicable law or agreed to in writing, software
# distributed under the License is distributed on an "AS IS" BASIS,
# WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied.
# See the License for the specific language governing permissions and
# limitations under the License.
#

# Fail when `aws s3 sync SRC DEST --delete [OPTIONS]` would delete anything in S3 (FLIP#2565).
#
# The FL kit upload targets (`upload-kits-to-s3`, `upload-creds-to-s3`) mirror a local workspace over a
# net's prefix. That is right for a net's first upload. A live net's kits are in S3, and a workspace
# usually holds only some of them (`add-fl-kits` restores only the CA state and the server kit), so a
# mirror would delete the other trusts' kits. Each target runs this before each real sync. It previews
# the sync and lists what would be deleted. ALLOW_S3_DELETE=1 skips it, for an operator who means it.
#
# Usage: refuse-s3-sync-delete.sh SRC DEST [aws s3 sync options]

set -euo pipefail

src="${1:?Usage: refuse-s3-sync-delete.sh SRC DEST [aws s3 sync options]}"
dest="${2:?Usage: refuse-s3-sync-delete.sh SRC DEST [aws s3 sync options]}"
shift 2

[ "${ALLOW_S3_DELETE:-}" = 1 ] && exit 0

# A failed preview fails the upload: it cannot show that nothing would be deleted.
preview="$(aws s3 sync "$src" "$dest" --delete "$@" --dryrun)"
deletes="$(grep '^(dryrun) delete: ' <<<"$preview" || true)"
if [ -n "$deletes" ]; then
    echo "$deletes" >&2
    echo "❌ Nothing uploaded: this would delete the $(wc -l <<<"$deletes" | tr -d ' ') object(s) above from $dest," >&2
    echo "   which the workspace $src does not hold. A live net's kits are changed with add-fl-kits or a" >&2
    echo "   one-file copy. To delete them anyway, run again with ALLOW_S3_DELETE=1." >&2
    exit 1
fi
