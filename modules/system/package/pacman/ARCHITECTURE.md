# Pacman maintenance hooks

This module owns pacman-contrib (including pacdiff and paccache) and
needrestart. The mirrorlist module owns only mirror policy,
Reflector and pkgstats. Hooks are copied into `/etc/pacman.d/hooks` by normal
asset publication; adding them to the manifest does not install them on the host.
The module also installs arch-wiki-lite for offline ArchWiki access.

`99-report-orphans.hook` runs after install, upgrade or removal transactions.
`pacman-report-orphans` queries `pacman -Qtdq` with a ten-second deadline. Exit 1
with no output is the normal empty result; stderr, contradictory output or other
statuses are errors. It only prints candidates and review/keep instructions.
Queries are allowed while the transaction lock remains held; no second package
transaction is started.

The Chaotic-AUR needrestart package supplies `/usr/share/libalpm/hooks/needrestart.hook`.
It runs after upgrade transactions. Topgrade detects this hook and skips its
own restart scan. Interactive checks offer restarts. Without a terminal,
needrestart falls back to listing candidates.

On the UKI host, mkinitcpio builds `/boot/EFI/Linux/arch-linux.efi` from
`/boot/vmlinuz-linux`. The default needrestart glob includes that kernel
input. It does not validate UKI generation. Compare `NEEDRESTART-KEXP` from
`sudo needrestart -b -k` with the UKI's `.uname` section after a kernel upgrade.

[Package maintenance](../topgrade/ARCHITECTURE.md) handles orphan removal
and Meld configuration review outside the transaction. The
Disks drawer owns cache deletion, Reflector owns mirror updates, mkinitcpio's
native hooks rebuild UKIs and System's info popup reports missing running-kernel
modules. No duplicate automatic implementation is added for these tasks.

References: [arch-update tasks](https://github.com/Antiz96/arch-update),
[ALPM hook format](https://man.archlinux.org/man/alpm-hooks.5.en).
