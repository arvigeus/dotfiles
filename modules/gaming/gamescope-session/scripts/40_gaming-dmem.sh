#!/usr/bin/env bash
set -Eeuo pipefail
target=${DOTFILES_SYSTEM_STAGE:-}/usr/local/lib/gaming-session/dmem.so
source_dir=$(dirname -- "${BASH_SOURCE[0]}")/..
temporary=$(mktemp -d)
trap 'rm -rf -- "$temporary"' EXIT
cc -O2 -Wall -Wextra -fPIC -shared -Wl,-z,relro,-z,now \
    "$source_dir/dmem.c" -ldl -o "$temporary/dmem.so"
install -Dm0644 "$temporary/dmem.so" "$target"

# Native archinstall services are enabled before AUR installation.
systemctl enable dmemcg-booster-system.service
