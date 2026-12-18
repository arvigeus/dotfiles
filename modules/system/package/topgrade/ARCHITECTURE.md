# Update integration

The System drawer launches `system-update` through its terminal helper, falling
back to `topgrade` if the launcher is unavailable. `system-update` invokes
Topgrade without a root wrapper. The managed fragment passes `--noconfirm`
through `linux.yay_arguments`, which Topgrade applies to the detected paru/yay
Arch package upgrade command. The fragment disables Topgrade's built-in Flatpak
step and replaces it with a custom command that updates user and system Flatpaks
using `--assumeyes`. It does not set global `misc.assume_yes`, so the other custom
commands do not receive Topgrade's `TOPGRADE_YES` opt-in. The Topgrade module
already declares the AUR package; it must be installed before using the button.
User-owned main configuration retains Topgrade's normal precedence over the
managed `topgrade.d/maintenance.toml` fragment.

The fragment enables Arch news (`show_arch_news`), leaves package-manager
selection to Topgrade and disables cleanup. Topgrade updates native/AUR packages,
Flatpaks and supported development tools. Disks remains the explicit cache-cleanup
entry point; package caches can also supply pacdiff merge bases.

Claude Code and Pi executables are managed by pacman/AUR. Disable their built-in
steps because they invoke executable self-updates. Claude's package launcher
sets `DISABLE_UPDATES=1`; Pi's step otherwise invokes `pi update --self` before
updating extensions. Keep `claude_code_plugins` enabled and update Pi extensions
with a custom `pi update --extensions` command, guarded for installations without
Pi. The separate qBittorrent search-plugin command remains enabled.

Topgrade 17.14.1 already skips packaged Bun, Deno, Codex and Zed self-updates by
installation path. OpenCode skips executable updates outside its script-install
directory while retaining plugin updates. uv handles externally managed builds
and still updates its tools/Python installations; mise checks `mise doctor` for
self-update availability (false for the installed Arch build). pip3 respects
Python's externally managed marker. Keep these steps and npm/pnpm/Cargo/plugin
updates enabled rather than disabling everything whose launcher belongs to
pacman. The module declares `cargo-update` through `extra.cargo_packages`; its
`cargo-install-update` executable is required for Topgrade to upgrade Cargo tools.
Topgrade's installed build has no self-update feature enabled.

Topgrade's built-in `config_update` launches pacdiff as root and preserves
DIFFPROG, but does not use pacdiff's sudoedit mode. This fragment disables that
step. Run `package-maintenance` explicitly to review orphans and run the Meld
module's `pacnew-review`. Topgrade does not
launch that interactive command.
Topgrade's native distribution summary still lists pacnew/pacsave files.

`pacnew-review` refuses root execution, explicitly exports `DIFFPROG=meld` and
runs `pacdiff --sudo --backup --cachedir <archive-view>`. Pacdiff invokes sudoedit
with Meld as SUDO_EDITOR
for viewing/editing protected files; copying/removal remains in pacdiff's normal
interactive workflow. No --newtab flag is supplied: the editor must wait for its
own comparison to close before sudoedit copies changes back. Automatic diff3
merge is distinct from the graphical editor and retains its native behavior.
Without interactive stdin or DISPLAY/WAYLAND_DISPLAY, the helper runs only
`pacdiff --output`. Arguments remain separate and can select pacdiff's native
find/three-way options. The default package-database scan excludes files left
behind by uninstalled packages; the distribution summary and optional --find
scan can reveal those files, subject to the user's directory access.

Pacdiff 1.13.1 recursively scans its cache even for a two-way View. Pacman's
private `download-*` directories are intentionally inaccessible to the regular
user and would produce permission warnings. The wrapper builds a temporary
symlink view of readable top-level `*.pkg.tar*` archive files from each
`pacman-conf CacheDir`, excluding signatures and directories. Earlier configured
caches win duplicate archive filenames. Passing this view to pacdiff retains old
merge bases without scanning partial-download directories. An EXIT trap removes
the view on success or failure; package archives, cache permissions and diagnostic
stderr are unchanged.

`package-maintenance` runs only as the regular user. Its numbered selectors accept
individual entries, all entries or an empty selection to skip. Orphan candidates
come from a bounded `pacman -Qtdq` query with validated names. After selection it
queries again, drops packages no longer orphaned and invokes
`sudo -- pacman -Rns -- <selected>` with native package confirmation still enabled.
A failed query never becomes an empty healthy result or a removal target list.

Orphan review failures preserve a nonzero exit status while allowing configuration
review to run. Without interactive stdin, only orphan reports and pacnew listings
run. The [pacman hooks](../pacman/ARCHITECTURE.md) handle restart checks.

References: [Topgrade configuration](https://github.com/topgrade-rs/topgrade/blob/main/config.example.toml),
[Arch updater](https://github.com/topgrade-rs/topgrade/blob/main/src/steps/os/archlinux.rs),
[config_update](https://github.com/topgrade-rs/topgrade/blob/main/src/steps/os/linux.rs),
[pacdiff modes](https://man.archlinux.org/man/pacdiff.8.en).
