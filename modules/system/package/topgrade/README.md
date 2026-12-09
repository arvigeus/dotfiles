# Updates

Run `system-update`, or use **Update system** in the System drawer. Topgrade updates
supported installed tools and shows Arch news through paru/yay. Arch package and
Flatpak upgrades run without confirmation prompts. To review orphan packages,
configuration changes, or services using replaced files, run
`package-maintenance` separately. Updates do not start that interactive review. Login/session services are left for logout or
reboot.

Claude Code and Pi update through the system package manager; their plugins and
extensions update separately through Topgrade.

Lemonade updates its installed backends and downloaded models. Model revisions
can change responses and require large downloads. Run `lemonade-update --check`
to preview, or `lemonade-update` to update them independently.

Pacnew review uses Meld. `pacnew-review` also runs it independently, using
sudoedit for protected files. Without a terminal or graphical session, it only
lists unresolved files. The default scan follows installed package backup entries;
`pacnew-review --find` also searches `/etc` for files left by removed packages.

Package caches remain available for rollback; use the Disks drawer for cleanup.
Personal Topgrade settings can override the defaults in
`~/.config/topgrade.d/maintenance.toml`.

See [implementation notes](ARCHITECTURE.md).
