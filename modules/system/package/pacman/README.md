# Package maintenance

After package transactions, hooks report orphan packages and services still
using replaced executable files. They do not remove packages or restart services.

Review orphans with `pacman -Qtd`. Keep a wanted dependency with
`sudo pacman -D --asexplicit <package>`.

Run `package-maintenance` separately from [Topgrade](../topgrade/README.md)
for interactive removal, Meld configuration review, and service restarts.
See [implementation notes](ARCHITECTURE.md) for hook behavior.
