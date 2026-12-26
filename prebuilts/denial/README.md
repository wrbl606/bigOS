# Denial shell packages (aarch64)

Prebuilt Arch Linux ARM packages from the signed Denial public-beta release,
installed by the starlte device layer because Denial is not in Arch's official
repositories (the installer's package gate only permits core/extra).

- Release: `v0.7.12` (`0.7.12-1`)
- Source commit: `3ad35d8718a6000a3343ff802e4b6fbf1976f07c`
- Release key fingerprint: `AE4108FA5E91E26BE0EE331E0F5B3AD16E023091`
- Upstream: <https://github.com/denialwm/denial>

`SHA256SUMS` pins the two package files. `RELEASE-METADATA.txt` and
`denial-repo-key.asc` are the upstream release metadata and public key.
The starlte device layer installs the packages with `pacman -U` after
verifying the checksums, then applies the bigOS session configuration.
