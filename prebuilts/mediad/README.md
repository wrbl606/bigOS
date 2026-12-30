# bigos-mediad prebuilt

`bigos-mediad` is the Rust trusted media broker built from `services/mediad`
(`zbus` 6.8 + Tokio 1.55). The image build has no Rust cross toolchain, so the
stripped `aarch64-unknown-linux-gnu` binary is checked in here and installed
to `/usr/local/lib/bigos/bin/bigos-mediad` by the installer and dev-image
scripts. `/usr/local/bin/bigos-mediad` execs it, falling back to the Python
implementation only on hosts without the prebuilt binary.

Rebuild in the `bigos-armbuild` container with the Arm toolchain/sysroot from
`build/cross-rust-samples.sh`:

```sh
podman exec bigos-armbuild bash -lc '
  cd /src && . "$HOME/.cargo/env"
  TC=/src/build/toolchain/arm-gnu-toolchain-14.2.rel1-x86_64-aarch64-none-linux-gnu/bin
  SYS=/src/build/arm-sysroot
  export CARGO_TARGET_AARCH64_UNKNOWN_LINUX_GNU_LINKER=$TC/aarch64-none-linux-gnu-gcc
  export CARGO_TARGET_AARCH64_UNKNOWN_LINUX_GNU_RUSTFLAGS="-C link-arg=--sysroot=$SYS -C link-arg=-Wl,-rpath-link,$SYS/usr/lib"
  export CARGO_TARGET_DIR=/src/build/arm-cargo-target
  cargo build --release --offline --target aarch64-unknown-linux-gnu \
    --manifest-path services/mediad/Cargo.toml
'
cp build/arm-cargo-target/aarch64-unknown-linux-gnu/release/bigos-mediad \
  prebuilts/mediad/bigos-mediad
```

Run host unit tests with `cargo test --offline --manifest-path
services/mediad/Cargo.toml` inside the same container.
