# Installing ztOS

This guide installs **ztOS BETA-1.3**. The release version is recorded in the
repository's `VERSION` file.

bigOS is a phone operating system on Arch Linux ARM: the Denial shell,
signed app bundles, an updater, and its hardware/system services. `ztos` builds it and installs it,
either into an emulator on your computer or onto a Samsung Galaxy S9.

```
installer/ztos                      the guided installer (asks for mode, target, and user)
installer/ztos install --mode build-install  build locally and install immediately
installer/ztos install --mode build-store    build locally and store image for later
installer/ztos emulator             start the emulator again later
installer/ztos guide                how installing on the phone goes, step by step
installer/ztos doctor               is this computer ready?
installer/ztos build --target gsi   the generic system image alone (for ztConflo)
```

> **Zero default credentials:** bigOS creates no default password. The shell
> user (`bigos`, UID 1000) is locked and has no sudo/wheel privileges; the
> first boot forces lock-screen passcode creation. Root is locked. Provision
> admin access explicitly with `--admin-key-file` and `--profile=dev` when
> needed; `--profile=prod` (default) omits rescue tools and disables sshd.


## What you need (starting-from-scratch configuration)

A Linux computer (x86-64 or ARM), about 15 GB free, and an internet
connection: the build downloads Arch Linux ARM and about 2 GB of packages.

### Arch Linux

```
sudo pacman -S --needed git python util-linux libarchive dosfstools mtools e2fsprogs \
    qemu-user-static qemu-user-static-binfmt qemu-system-aarch64 edk2-aarch64 \
    qemu-hw-display-virtio-gpu qemu-hw-display-virtio-gpu-gl \
    qemu-hw-display-virtio-gpu-pci qemu-hw-display-virtio-gpu-pci-gl qemu-ui-gtk qemu-ui-opengl
```

### Debian / Ubuntu (tested on Ubuntu 24.04/26.04)

The build needs `bsdtar` (`libarchive-tools`), mtools (`mcopy`, `mmd`),
`sfdisk` (`util-linux`), `mke2fs` (`e2fsprogs`), `mkfs.fat` (`dosfstools`),
`unshare`/`newuidmap` (`uidmap`), and aarch64 qemu-user binfmt:

```
sudo apt-get update
sudo apt-get install -y --no-install-recommends \
    git python3 uidmap libarchive-tools mtools dosfstools e2fsprogs \
    qemu-user-static binfmt-support xz-utils zstd cpio \
    qemu-system-arm qemu-efi-aarch64
```

**aarch64 binfmt must be registered** before `installer/ztos build` can run
Arch Linux ARM binaries through chroot. On a normal systemd host:

```
sudo systemctl restart systemd-binfmt
cat /proc/sys/fs/binfmt_misc/qemu-aarch64     # must exist
```

If that file is missing (for example in a container without `systemd` as
PID 1, or if the package post-install was skipped), mount binfmt_misc and
register the packaged snippet once:

```
sudo scripts/dev/setup-binfmt-aarch64.sh
```

**Ubuntu 24.04+ unprivileged user namespaces:** Ubuntu's AppArmor restriction
(`kernel.apparmor_restrict_unprivileged_userns=1`) can make the non-root
`unshare --map-auto --map-root-user` build fail with `Permission denied` /
`cannot change root filesystem propagation`. Allow unprivileged user
namespaces (persist across reboots):

```
echo 'kernel.apparmor_restrict_unprivileged_userns=0' | \
    sudo tee /etc/sysctl.d/90-bigos-userns.conf
sudo sysctl --system
```

Alternatively, run the build as root (`sudo python3 installer/ztos build ...`),
which uses plain mount/PID namespaces and does not need subordinate IDs. The
recommended unprivileged path also needs a subordinate ID range:

```
grep "^$USER:" /etc/subuid || sudo usermod --add-subuids 100000-165535 --add-subgids 100000-165535 "$USER"
grep "^$USER:" /etc/subgid
# log out and back in after changing subuid/subgid
```

ARM programs run through qemu-user, so a build takes 30–60 minutes. Check
every prerequisite with `python3 installer/ztos doctor` before starting.

Instead of the `pacman` packages above, run the installer from the repository's
Nix development shell. It supplies QEMU, the aarch64 UEFI firmware, and the
image and build tools:

```sh
nix develop
./installer/ztos install --target qemu
```

On x86-64 hosts you still need `qemu-user-static-binfmt` on Arch Linux, or
`boot.binfmt.emulatedSystems = [ "aarch64-linux" ];` on NixOS.

## Trying it in the emulator

```
installer/ztos install --target qemu
```

It asks for the shell profile (`prod` is the secure default), a user name
(`bigos`), the phone's name and your time zone. There is no default password:
the image is built with locked accounts and the first boot forces lock-screen
passcode creation. The build writes the bootable disk image to
`build/ztos/qemu/ztos-qemu.img`; then it can start a window shaped like a
phone (540×1110). A non-interactive production build is:

```
python3 installer/ztos build --target qemu --profile=prod --user bigos --timezone UTC
```


- **The mouse is your finger.** Click to tap, drag to swipe, hold to hold.
- **Escape** is the phone's back button.
- **The computer's keyboard** types, or use the on-screen one.
- **ssh** is disabled in `--profile=prod` (and in dev it is key-only for the
  separate `admin` account provisioned with `--admin-key-file`). Use the
  emulator console or a dev build with a seed passcode when automating tests.

The emulator has no modem, sensors or battery, so the phone-only parts of
ztOS stay off there.

## Installing on a Galaxy S9 (SM-G960, "starlte")

> **Read the [known quirks](../README.md#known-quirks) first** (the modem and sensor hub sometimes need a pass through TWRP).
>
> **This erases the phone.** Android and everything in the phone's user data
> are replaced. The phone's identity (IMEI and modem calibration, in the EFS
> partitions) is never touched.

```
installer/ztos guide                 read this first
installer/ztos install --target starlte
```

1. **Unlock the bootloader and put TWRP in RECOVERY.** In Android: Settings >
   Developer options > OEM unlocking. Then, from download mode (Volume Down
   + Bixby + Power), flash TWRP for starlte with Odin or Heimdall.
2. **Back up what you want to keep.**
3. **Start TWRP:** power off, then hold Volume Up + Bixby + Power. Plug the
   phone into the computer (`adb devices` shows it as `recovery`). Then save
   the stock partitions the installer verifies before flashing:
   `scripts/backup-starlte.sh` writes `stock/BOOT.img`, `stock/RECOVERY.img`
   and `stock/EFS.img` from TWRP (add partition names to save more).
4. **Run the installer.** It builds ztOS's boot image and system, then:
   - builds the Galaxy S9 boot image with WLAN enabled; the build applies the
     Exynos9810 PCIe and pinctrl resume fixes automatically
   - asks you to **type `ERASE`** before writing the system to USERDATA from
     TWRP over adb, in 256 MiB pieces that are each checked (if the cable
     comes out, run it again and it carries on)
   - writes the boot image to BOOT, and reads it back to check it
   - restarts the phone
5. **The first start takes about a minute** while ztOS grows to fill the
   storage. Then the Welcome app shows how ztOS is used.

The phone image arms `zboot-firstboot.service` on every build, including
reused build trees. It expands the ext4 filesystem to fill the existing
USERDATA partition. Failed initialization keeps its marker so the next boot
retries. Check the result with `df -h /`.

If the phone ever fails to start, it falls back to TWRP by itself. Run the
installer again from step 3.

The Wi-Fi resume support is part of the phone kernel/device tree, not a
separate package. A fresh install that rebuilds the boot image includes it.
Choosing to reuse a previously built `out/ztos-boot.img` reuses that image as
is; rebuild it from the current source to include later kernel fixes.

## What you get

| | |
|---|---|
| Shell | Denial, and only Denial: no other desktop is installed |
| First start | Welcome: Start and tiles, getting around (back, the app switcher, the action centre, the keyboard), your apps, making apps |
| Apps | Settings, Files, Music UI, GNOME Terminal, browser build hook; bundled Phone/Messaging/People/DevTest/App Store and PySide6 SDK were dropped in the bigOS fork |
| Updates | Signed `bigos-updated` service + sandboxed Flutter `com.bigos.updates` app (see `docs/UPDATER.md`) |
| Media | Headless `bigos-mediad` broker + separate UID media worker; Flutter UI scaffold in `apps/player/` |
| Developing | Signed `manifest.json` + `.minisig` apps installed with `bigos-appctl` (no shared zygote) |

## The GSI and device layers (BETA-1)

ztOS is a generic system image (GSI) plus a device layer per phone, meeting
at ztOSIAL (`design/ztOSIAL.md`). Every build is the GSI's part first, then
the target's layer from `devices/<dir>/` (`layer.sh`, `vendor/ztos/manifest.toml`,
`overlay/`, `packages.txt`): `starlte` takes `devices/samsung-starlte`, `qemu`
takes `devices/qemu-virt`.

```
installer/ztos build --target gsi   build/ztos/gsi/ztos-gsi-<version>-aarch64.tar.zst (+ .sha256)
```

The GSI has no user, no kernel and no device layer: ztConflo
(`ztconflo build <phone> --gsi <that tarball>`) adds the phone's. After the
repositories are split, point the installer at a device repository checkout
with `ZTOS_DEVICE=<path>`.

## How the build works

`installer/ztos_installer/build.py`:

1. Unpacks Arch Linux ARM in a user namespace (root and the system users
   mapped onto your subordinate IDs).
2. Runs ARM `pacman` in a chroot through qemu-user to install the packages in
   `os/packages/`.
3. Builds bigOS system services from `services/system/` inside the system and installs
   security spine from `bigos/`.
4. Adds `os/overlay/` (identity, session, tiles, fonts) and the target's own
   overlay (`devices/<id>/` + `device.toml`), plus the rootfs overlay.
5. Provisions locked, zero-default accounts (`bigos` UID 1000 no
   sudo/wheel/docker, `admin` UID 1001 key-only, both locked; root locked),
   enforces CVE package floors, runs image security gates, enables services,
   and writes:
   - for the emulator, a GPT disk with systemd-boot and the generic kernel
   - for the phone, the system image for USERDATA (the boot image comes from
     the shared device hook `scripts/build-device.sh samsung-starlte
     --boot-only`, which uses `devices/samsung-starlte/{kernel,boot}/` and
     `boot-image.json`)
