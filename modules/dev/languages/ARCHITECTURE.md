# Language toolchains

The Rust module installs Arch's `rustup` package, which owns the toolchain proxies
and rustup updates. `CARGO_HOME` and `RUSTUP_HOME` use `$XDG_DATA_HOME/cargo` and
`$XDG_DATA_HOME/rustup`; Cargo binaries remain on PATH through environment.d.
The extra-package executor installs/updates stable with the default profile plus
Clippy, rustfmt, rust-src and rust-analyzer, then selects stable as the user default
before AUR or Cargo builds. These commands run as the regular user in the real
home, including on fresh installations. Project toolchain overrides remain native
rustup behavior. Topgrade's Rust step updates toolchains; pacman updates rustup.

See [rustup profiles](https://rust-lang.github.io/rustup/concepts/profiles.html)
and [environment variables](https://rust-lang.github.io/rustup/environment-variables.html).

The Node.js module sets `PNPM_HOME` to `$XDG_DATA_HOME/pnpm` and adds
`$PNPM_HOME/bin` to PATH through environment.d for login shells and user services.
pnpm 11 and newer keep global executables in that `bin` subdirectory. The system
package owns pnpm itself; `pnpm setup` is unnecessary.

The Go module sets `GOPATH` to `$XDG_DATA_HOME/go`, so the default module cache
and `go install` binaries live there. Its build cache uses `$XDG_CACHE_HOME/go-build`;
the Go environment file remains under `$XDG_CONFIG_HOME/go`.
