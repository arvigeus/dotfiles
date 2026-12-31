# Updates

Run `system-update`, or use **Update system** in the System drawer. Topgrade updates
supported installed tools and shows Arch news through paru/yay. Arch package and
Flatpak upgrades run without confirmation prompts. After Arch upgrades,
needrestart offers service restarts
when it has an interactive terminal. Run `sudo needrestart -r i` to review
them again or `sudo needrestart -k` to check for a pending kernel reboot.

The summary omits skipped steps by default. Use `system-update --show-skipped`
to see why steps were skipped. Verbose mode also includes them.

Run `package-maintenance` separately to review orphan packages and configuration
changes.

Claude Code and Pi update through the system package manager; their plugins and
extensions update separately through Topgrade.

Pacnew review uses Meld. `pacnew-review` also runs it independently, using
sudoedit for protected files. Without a terminal or graphical session, it only
lists unresolved files. The default scan follows installed package backup entries;
`pacnew-review --find` also searches `/etc` for files left by removed packages.

Package caches remain available for rollback; use the Disks drawer for cleanup.
Personal Topgrade settings can override the defaults in
`~/.config/topgrade.d/maintenance.toml`.

See [implementation notes](ARCHITECTURE.md).
