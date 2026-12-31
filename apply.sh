#!/usr/bin/env bash
set -euo pipefail
usage() {
    cat << 'EOF'
Usage: ./apply.sh [--dry-run] [--no-package-review]
       ./apply.sh --restart-shell

  --dry-run           Preview changes without applying them.
  --no-package-review Skip the interactive review of extra packages.
  --restart-shell     Restart only the current user's Quickshell service.
EOF
}

dry_run=false
restart_shell=false
for argument in "$@"; do
    case $argument in
        --dry-run) dry_run=true ;;
        --no-package-review) ;;
        --restart-shell) restart_shell=true ;;
        --help | -h)
            usage
            exit 0
            ;;
        *)
            usage >&2
            exit 1
            ;;
    esac
done
[[ $EUID != 0 ]] || {
    echo 'Run ./apply.sh as your regular user.' >&2
    exit 1
}
if $restart_shell; then
    if (($# != 1)); then
        usage >&2
        exit 1
    fi
    exec systemctl --user restart desktop-shell.service
fi
repo_dir=$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd)
if ! $dry_run; then
    "$repo_dir/validate.sh"
fi
sudo_environment=(DOTFILES_DIFF_EDITOR=meld)
for variable in DISPLAY WAYLAND_DISPLAY XDG_RUNTIME_DIR XDG_CONFIG_HOME \
    XDG_DATA_HOME XDG_STATE_HOME XDG_CACHE_HOME DBUS_SESSION_BUS_ADDRESS \
    XAUTHORITY; do
    if [[ -n ${!variable:-} ]]; then
        sudo_environment+=("DOTFILES_DIFF_$variable=${!variable}")
    fi
done
exec sudo env "${sudo_environment[@]}" python3 \
    "$repo_dir/scripts/apply-config.py" "$repo_dir/user-configuration.json" "$@"
