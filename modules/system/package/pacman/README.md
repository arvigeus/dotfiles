# Package maintenance

Pacman reports orphan packages after transactions. After upgrades, needrestart
checks for outdated services and a pending kernel reboot.

Review orphans with `pacman -Qtd`. Keep a wanted dependency with
`sudo pacman -D --asexplicit <package>`.

Run `package-maintenance` separately from [Topgrade](../topgrade/README.md)
for interactive orphan removal and Meld configuration review.
See [implementation notes](ARCHITECTURE.md) for hook behavior.
