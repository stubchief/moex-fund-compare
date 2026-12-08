#!/usr/bin/env bash
# Converts every certificate found under SRC (.cer / .crt / .pem in any letter case, DER or
# PEM, subfolders included) to PEM *.crt in DST, the format `update-ca-certificates` expects.
# Usage: install-certs.sh <src_dir> <dst_dir>
set -euo pipefail

src="${1:?source dir}"
dst="${2:?destination dir}"
mkdir -p "$dst"

count=0
while IFS= read -r f; do
    name="$(basename "${f%.*}")"
    out="$dst/${name}.crt"
    if openssl x509 -in "$f" -out "$out" 2>/dev/null; then
        :   # already PEM
    elif openssl x509 -inform DER -in "$f" -out "$out" 2>/dev/null; then
        :   # DER converted to PEM
    else
        echo "ERROR: $f is not a valid X.509 certificate (PEM or DER)" >&2
        exit 1
    fi
    echo "installed: ${f#"$src"/} -> $(basename "$out")"
    count=$((count + 1))
done < <(find "$src" -type f \( -iname '*.cer' -o -iname '*.crt' -o -iname '*.pem' \) | sort)

if [ "$count" -eq 0 ]; then
    echo "ERROR: no .cer/.crt/.pem files found in infra/certs/ (see infra/certs/README.md)." >&2
    echo "Contents of the directory as seen by the image build:" >&2
    ls -laR "$src" >&2 || true
    exit 1
fi
