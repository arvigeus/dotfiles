#!/usr/bin/env bash
set -Eeuo pipefail

user=${1:?Username required}
IFS=: read -r _ _ uid gid _ home _ < <(getent passwd "$user")
[[ $uid != 0 && $home == /* && $home != / ]]

codex_home="$home/.local/share/codex"
install -d -o "$uid" -g "$gid" -m 0700 "$codex_home"

launcher=()
if ((EUID != uid)); then
    launcher=(runuser -u "$user" --)
fi

run_codex() {
    "${launcher[@]}" env \
        HOME="$home" \
        XDG_CONFIG_HOME="$home/.config" \
        XDG_DATA_HOME="$home/.local/share" \
        XDG_STATE_HOME="$home/.local/state" \
        XDG_CACHE_HOME="$home/.local/cache" \
        CODEX_HOME="$codex_home" \
        codex "$@"
}

cd -- "$home"

run_codex plugin marketplace add GoogleChrome/modern-web-guidance
run_codex plugin add modern-web-guidance@googlechrome
