# Device layout template

Every `devices/<codename>/` directory should contain:

```text
device.toml                      # bigOS runtime/security contract
device-<codename>/               # pmOS/Nura-compatible package
  APKBUILD
  deviceinfo                     # standard pmOS/Nura deviceinfo
  modules-initfs
  kernel-cmdline.conf
kernel/
  APKBUILD                       # linux-postmarketos-<soc>
  config-<flavor>.<arch>
  config-additions
  patches/                       # NNNN-name.patch, ordered, licensed headers
  dts/                           # DTS derivation/patch inputs
  modules.toml                   # out-of-tree module manifest
boot/
  boot-image.json                # boot loader/partitions/offsets/fallback
  README.md
  uniloader/                     # patches/build inputs only, no binaries
overlay/, vendor/, packages.txt, layer.sh, driver-guards.toml,
graphics-quirks.env              # bigOS runtime files
install.json                     # optional Cheip/Nura manual flashing metadata
```

Run `scripts/validate-device.sh <codename>` before building.
