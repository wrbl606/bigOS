# bigOS

**Fork of ztOS** — a security-first minimal phone OS for the Galaxy S9 (starlte) with QEMU-first verification.
What changed in each release: [CHANGELOG.md](CHANGELOG.md).

ztOS is a phone operating system: the **ztMETRO** shell (Windows Phone 8.1's
look and motion) on Arch Linux ARM and mainline Linux, with its own apps, an
updater and an SDK for apps in Python and Qt. The ztMETRO Shell and its components are written in C, and accelerated with OpenGL. Currently its ported for a Samsung Galaxy
S9 (starlte), and I am hoping to expand supports for more devices in the future :).

> This ROM is in Beta, The installer is not tested on real hardware, open a issue in this github repo if you have any issues with it

>Your warranty is now void. I am not responsible for bricked devices, dead SD cards, thermonuclear war, or you getting fired because the alarm app failed. Please do some research if you have any concerns about features included in this ROM before flashing it! YOU are choosing to make these modifications, and if you point the finger at me for messing up your device, I will laugh at you.

**To install it:** `installer/ztos` (see [installer/README.md](installer/README.md) for the full starting guide and prerequisites).
The installer lets you choose between:
1. **Auto Download Prebuilt image and install** (zero default credentials; first boot forces passcode creation)
2. **Build image in this PC and install** (zero-default provisioning; builds via QEMU user emulation)
3. **Build image in this PC and store** (builds and exports the image without flashing)

### Build prerequisites on this machine (quick start)

- **Arch:** `sudo pacman -S --needed util-linux libarchive dosfstools mtools e2fsprogs qemu-user-static qemu-user-static-binfmt` (plus the QEMU emulator packages listed in `installer/README.md`).
- **Debian/Ubuntu:** `sudo apt-get install -y uidmap libarchive-tools mtools dosfstools e2fsprogs qemu-user-static binfmt-support xz-utils zstd cpio`.
- **Register aarch64 binfmt:** `sudo systemctl restart systemd-binfmt`; verify `/proc/sys/fs/binfmt_misc/qemu-aarch64` exists. If not (for example in a container without systemd as PID 1), run `sudo scripts/dev/setup-binfmt-aarch64.sh`.
- **Ubuntu 24.04+ user namespaces:** if `unshare --map-auto --map-root-user` fails, run `echo 'kernel.apparmor_restrict_unprivileged_userns=0' | sudo tee /etc/sysctl.d/90-bigos-userns.conf && sudo sysctl --system` (or run the build as root).
- **Subordinate IDs (non-root builds):** ensure `grep "^$USER:" /etc/subuid` and `/etc/subgid` are present, then log out and back in.
- **Verify:** `python3 installer/ztos doctor` must end with `this computer can build ztOS`.
- **Build QEMU (secure prod default):** `python3 installer/ztos build --target qemu --profile=prod --user bigos --timezone UTC`.
- **Configuration details and troubleshooting:** [installer/README.md](installer/README.md#what-you-need-starting-from-scratch-configuration).

**Jump to:** [Screenshots](#screenshots) · [Status: what works](#status) · [**Known quirks**](#known-quirks) (read before flashing) · [What is where](#what-is-where) · [License](#license)

## Repositories

Since BETA-1 ztOS is a generic system image (GSI) plus one device layer per
phone, meeting at ztOSIAL, the Zerone Technologies Operating System Interface Abstraction Layer ([design/ztOSIAL.md](design/ztOSIAL.md)). Each part
has its own repository in the organisation; this one keeps everything in one
tree, and `scripts/split/split.py` cuts it into them.

| Repository | What it holds |
|---|---|
| [ztos-core](https://github.com/Zerone-Laboratories/ztos-core) | ztMETRO, the apps, the SDK, Android support and the system files in the GSI |
| [ztos-ial](https://github.com/Zerone-Laboratories/ztos-ial) | ztOSIAL: the interfaces, `ztos-iald`, the CLI, the C and Python clients, the porting guide (LGPL-2.1-or-later) |
| [ztos-build](https://github.com/Zerone-Laboratories/ztos-build) | the installer and `ztos build --target gsi` |
| [ztos-device-samsung-starlte](https://github.com/Zerone-Laboratories/ztos-device-samsung-starlte) | the Galaxy S9's device layer: kernel, firmware, drivers, ztOSIAL backends |
| [ztos-devices](https://github.com/Zerone-Laboratories/ztos-devices) | ztConflo's registry of phones |
| [ztconflo](https://github.com/Zerone-Laboratories/ztconflo) | builds ztOS for other phones, from the GSI (`--gsi`) |

## Screenshots

From a Galaxy S9 running ztOS (taken from the live display with `scripts/phone-grab.sh`).

<table>
<tr>
<td align="center"><img src="docs/screenshots/start.png" width="230"><br><b>Start</b></td>
<td align="center"><img src="docs/screenshots/app-list.png" width="230"><br><b>App list</b></td>
<td align="center"><img src="docs/screenshots/networking.png" width="230"><br><b>Cellular + SIM</b></td>
<td align="center"><img src="docs/screenshots/sensors.png" width="230"><br><b>Sensors</b> (ZrnDevTest)</td>
<td align="center"><img src="docs/screenshots/about.png" width="230"><br><b>About</b></td>
</tr>
</table>

## What is where

| | |
|---|---|
| `ial/` | ztOSIAL: the hardware interfaces between the GSI and a phone ([ial/README.md](ial/README.md)) |
| `devices/` | device layers + pmOS/Nura-style hardware packaging: `samsung-starlte` (the S9: `kernel/`, `device-samsung-starlte/`, `boot/`) and `qemu-virt` |
| `installer/` | `ztos`, the installer: builds ztOS and installs it in QEMU or on the phone |
| `os/` | what makes the system bigOS/ztOS: package lists, identity, session, default tiles, fonts |
| `ztmetro/` | the shell, its toolkit (ZrnMetroCore), Settings/Files/Camera/Sound and the system daemons (bundled Phone/Messaging/People/DevTest were dropped) |
| `kernel/`, `initramfs/`, `scripts/` | shared kernel helper/licence, the start-up program, build/flash/validation scripts (device kernel inputs live in `devices/<codename>/kernel/`) |
| `audio/`, `modem/`, `sensors/`, `power/`, `leds/`, `haptics/`, `firmware/` | the phone's hardware support, as loadable kernel modules |
| `rootfs/` | the phone's own system files (USB link, charger, fallbacks) |
| `stock/` | the phone's stock firmware and its EFS backups: never modified |
| `archive/` | everything else from bring-up (recordings, screenshots, logs); `archive/MANIFEST.txt` says where each came from |
| `build/`, `out/` | build inputs and outputs (not in the repository) |

## Development shell (Nix)

On Arch Linux, `nix develop` gives you the toolchain, the ztMETRO libraries,
QEMU, and the image tools without installing them with `pacman`:

```sh
nix develop
./installer/ztos install --target qemu
```

The shell provides `qemu-system-aarch64`, `qemu-user`, `qemu-img`, and the
aarch64 UEFI firmware through `ZTOS_EDK2`, so the emulator works without Arch's
`edk2-aarch64`. It also carries wlroots 0.20, Wayland, GTK, Python, and the
kernel build tools. The first `nix develop` downloads about 2 GB; on x86-64 it
also builds the aarch64 UEFI firmware once.

Two things stay host configuration, because a shell cannot set them:

- on x86-64 hosts, aarch64 binaries need binfmt: `qemu-user-static-binfmt` on
  Arch Linux, `qemu-user-static` + `scripts/dev/setup-binfmt-aarch64.sh` on
  Debian/Ubuntu (the guide covers this), or
  `boot.binfmt.emulatedSystems = [ "aarch64-linux" ];` on NixOS;
- the build runs in a user namespace, so your account needs a subordinate ID
  range in `/etc/subuid` and `/etc/subgid` (on Ubuntu 24.04+ also allow
  unprivileged user namespaces if AppArmor restricts them; see the guide).

The shell is provided for `x86_64-linux` and `aarch64-linux`. It is the
development environment for the Arch Linux ARM port, not the NixOS image
builder.

## ztOS's parts

| Name | What it is |
|---|---|
| ztMETRO | the shell: Start, the app list, the action centre, the keyboard, the lock screen |
| ztOSCoreSensorFramework (`ztoscsf`) | starts and watches every piece of hardware support, and reports what fails; runs the sensor hub (`ztoscsf-sensorhub`) and the sensors (`ztoscsf-sensord`) |
| ztOSCoreNetworking | the modem (`ztoscorenetworking-modem`), calls, messages and mobile data (`ztoscorenetworkingd`), and Wi-Fi joining (`ztoscorenetworking-wifi`) |
| ztOSCirrusAudio (`ztoscirrusaudio`) | sound: the audio DSP and the Cirrus speaker amplifiers |
| zrnperfd | power: dynamic boost and core power-down |
| ztos-update | the updater, with the Updates app |

---

## Status

Samsung Galaxy S9 (SM-G960F, `starlte`, Exynos 9810), mainline Linux 7.1. In
the style of postmarketOS's device pages: what was tried on the phone itself
(*tested*) and what is written but not yet exercised with real use (*untested*).

**Works**: tried, and does what it should. **Partial**: some of it works; the
notes say what. **Broken**: tried, does not work. **Not started**: nothing yet.

### Hardware

| Category | Feature | Status | Notes |
|---|---|---|---|
| Boot | Booting from internal storage (UFS) | Works | Falls back to TWRP by itself after a crash or watchdog reset |
| Boot | Charging while off | Works | Off with a charger in, it stays in a minimal start until the battery reaches 10 %, then starts ztOS; tested |
| Display | Panel, 1440x2960 | Works | DECON scanout |
| Display | Brightness | Works | Manual, and automatic from the light sensor |
| Display | Colour tone | Works | OpenTone in ztoscsf-sensord: the hub's light sensor reports the room's colour temperature, and the screen's white follows it part of the way (5000–6500 K); Settings > display |
| Input | Touchscreen | Works | S6SY761, multi-touch |
| Input | Power and volume keys | Works | Screen off and on; volume steps with the on-screen indicator |
| Input | Vibration | Works | Strength per kind of touch, set in Settings > haptics |
| Input | Notification light | Works | Charging, charged, low battery (breathing), rapid boost (white blink) |
| 3D | GPU | Works | Mali-G72 MC18 through Panfrost, OpenGL ES 3.1 |
| CPU | All 8 cores, frequency scaling | Works | The big cores are powered down when idle and brought back on demand (zrnperfd) |
| CPU | Suspend / Idle Power-Down | Works | Per-core C2 power-down active on efficiency cores via zrn-cpuidle with MCT hardware broadcast timer; big cores dynamically offlined via zrnperfd with Rapid Boost |
| Power | Battery and charger | Works | MAX17042 gauge, MAX77705 charger |
| Network | Wi-Fi | Works | BCM4361; join, forget, details and per-network signal in Settings; PCIe link and Wi-Fi reconnect passed two AP hardware-sleep cycles |
| Network | Bluetooth | Works | Scanning and pairing tested |
| Network | Mobile data (4G) | Works | Samsung IPC through ztOSCoreNetworking; access point set in Settings |
| Network | USB networking to a computer | Works | 172.16.42.1 (the computer gets 172.16.42.2), plus a serial console |
| Modem | SIM, registration, signal | Works | The modem runs exactly as stock does; EFS (IMEI, calibration) is never altered |
| Modem | SMS | Partial | Sending works; receiving is written and untested with a real message |
| Modem | Calls | Partial | Placing and answering connect; the call's sound is not routed, so nobody is heard |
| Audio | Speaker | Works | The audio DSP and the Cirrus amplifiers, through ztOSCirrusAudio |
| Audio | Microphone, headphones | Not started | |
| Sensors | Ambient light | Works | Through the sensor hub (ztOSCoreSensorFramework) |
| Sensors | Motion (accelerometer, gyroscope) | Partial | Readable in ZrnDevTest; nothing in the shell uses it yet |
| Camera | Cameras | Not started | |
| Location | GPS | Not started | |
| Other | NFC, fingerprint, Bixby key | Not started | |

### Software

| Category | Feature | Status | Notes |
|---|---|---|---|
| Shell | ztMETRO: Start, tiles, app list, search, lock screen | Works | Windows Phone 8.1's look and motion, measured against reference video |
| Shell | App switcher, action centre | Works | |
| Shell | On-screen keyboard | Partial | Works; the new behaviour (it lies over the app and lifts it so the text box stays in sight, instead of resizing the app) is written and not yet seen working |
| Shell | Notifications, media banner | Works | A freedesktop notification service, plus a push client (ntfy) |
| Shell | Haptics | Works | |
| Power | Dynamic boost | Works | Efficiency cores only until the app in front needs more; then big cores, then everything |
| Apps | Settings | Works | Wi-Fi, mobile, haptics, quick actions, theme and more |
| Apps | Phone, Messaging, People | Works | In the same style as Settings |
| Apps | ZrnDevTest | Works | What the hardware reports |
| Apps | Firefox, Chromium, terminal | Works | Ordinary Linux apps, shown by ztMETRO as windows |
| System | Updates | Works | A daily check, a notification, and an Updates app (tested in the emulator) |
| System | Installer (`installer/ztos`) | Partial | QEMU builds, installs and boots; the phone flow is implemented but not yet validated end to end on a fresh install |
| SDK | ztOS SDK (apps in Python and Qt) | Works | Build, install, run, logs, uninstall from the app list; first start is slower than the native apps' |
| Emulator | ztOS in QEMU | Partial | Boots and runs; slow, because the phone is fully emulated |

## Known quirks

Things that can go wrong on the phone, and what to do. Some are unfinished
engineering, some are the price of running Samsung's own firmware.

**1. The modem or the sensor hub does not come up, or goes offline.** The
signs: no signal and no registration under Settings > cellular + SIM, and no
data, SMS or calls (modem); the light sensor reads nothing, automatic
brightness stops and ZrnDevTest's sensors page is empty (sensor hub). It
tends to follow a forced reboot (Power + Volume Down) or a crash. What brings
them back is **one pass through TWRP**: reboot into recovery, then back into
ztOS.

    systemctl reboot --reboot-argument=recovery     # or hold Volume Up + Bixby + Power
    adb shell reboot                                # once TWRP is up

Samsung's own kernel in TWRP powers the hub's supply and sets up its pins at
boot, which ours does not yet do (the details and the register dump to compare
are in [sensors/README.md](sensors/README.md)). Try a service restart first
(`ztoscsf-sensorhub`, or `ztoscorenetworking-modem`; the networking daemon
follows it). Restarting only the daemon leaves the modem deaf until the modem
service is restarted too. (A phone installed before the component names were
settled has them as `zrn-sensorhub`, `zrn-modem` and `zrn-modemd`;
`scripts/dev/migrate-names.sh` moves it over.)

**2. A driver that crashed while loading is not loaded again at the next
boot.** This stops a crash from becoming a boot loop. The modem, the sensor hub
and sound each leave a mark file while their driver loads
(`/var/lib/ztoscorenetworking/modem-loading`, `/var/lib/ztoscsf-sensorhub/loading`,
`/var/lib/ztoscirrusaudio/loading`); if it is still there at the next boot, the
driver is skipped. Remove the mark and reboot to try again.

**3. Do not `rmmod` a driver module to try a new build: reboot instead.** A
failed unload has left the phone unable to shut down.

**4. Powering down cores needs `zrn-hotplug.ko`.** Without it, a core taken
offline on this kernel does not come back. zrnperfd only touches cores when
the module is loaded, and never takes the last core of a cluster offline.

**5. There is no suspend.** The big cores do not wake from it, so with the
screen off the phone runs at its lowest clocks instead. Idle battery use is
higher than Android's.

**6. The clock resets at every boot** until the phone gets the time from the
network. Offline, the lock screen can show an old date, and anything built on
the phone needs `date -s` first.

**7. ztOS needs the stock Android partitions to stay on the phone.** The
modem's boot daemon (`cbd`) and the sensor hub's daemon (`lhd`) are Samsung's
own Android programs, run from a read-only root assembled from the phone's
SYSTEM and VENDOR partitions (`zrn-android-root`). The installer writes only BOOT
and USERDATA; do not wipe the others. The EFS partitions (IMEI, calibration)
are never touched.

**8. Calls connect, but nobody is heard.** The call's audio is not routed yet.

**9. Automatic brightness and the slider fight.** While automatic brightness is
on, the Settings slider and the action centre tile move the screen only until
the light in the room next changes.

**10. An SDK app's first start is slower than a native app's.** It loads Qt for
Python (about a second more); the warm runtime that removes most of that is
started by the first SDK app after boot.

**11. The emulator is slow, and its screen is black for the first minutes.** The
whole phone is emulated on your computer's CPU. It draws with software OpenGL by
default; `ztos emulator --gl` uses your GPU, but some drivers (NVIDIA, on laptops
with two GPUs) make QEMU stop with `eglMakeCurrent failed: EGL_BAD_ACCESS`.

## The phone port: mainline Arch Linux ARM on a Galaxy S9

Arch Linux ARM on **mainline Linux 7.1**, booting from the phone's internal UFS
on a Samsung Galaxy S9, **SM-G960F** (starlte, Exynos 9810). This is phase 1 of
[the spec](https://claude.ai/code/artifact/d8b8e60d-3e15-4597-a461-0315317ed0a0),
with one change the spec did not anticipate: the kernel is mainline, not the
downstream 4.9, so the spec's top risk — systemd 258 needing Linux ≥ 5.4 — does
not exist. The boot stage is a plain initramfs, not yet the two-entry menu; the
microSD / postmarketOS half is untouched.

## State

| | |
|---|---|
| Kernel | mainline 7.1.0 + the Exynos 9810 drivers of [SheroAbi/galaxy-s9plus-mainline-linux](https://github.com/SheroAbi/galaxy-s9plus-mainline-linux), device tree derived for starlte |
| Userspace | Arch Linux ARM aarch64, systemd, 0 failed units, root grown to 53 G on `USERDATA` |
| Boot | normal power-on → Arch; `reboot recovery` → TWRP; a panic or watchdog reset → TWRP |
| Reached over | USB: admin key-only SSH when provisioned (`--profile=dev --admin-key-file`); prod disables sshd |
| Works | all 8 cores with frequency scaling (M3 to 2704 MHz, thermal capped), UFS, USB gadget (NCM + ACM), **GPU: Mesa 26.2 Panfrost on Mali-G72 MC18, GLES 3.1, glmark2 570**, **DECON scanout 1440x2960**, touch (S6SY761), battery + charger (MAX17042 / MAX77705), **Wi-Fi (BCM4361), joined from Settings**, watchdog, **sound: speaker and DSP (ztOSCirrusAudio)**, **mobile network: 4G data, SMS, placing and answering calls (ztOSCoreNetworking)**, sensors (ztOSCoreSensorFramework), notification light, vibration, core power-down |
| Still missing | camera, Bluetooth, the sound of calls (a call connects, but its audio is not routed yet), suspend (the M3 cores do not come back) |

Zero default credentials: the shell user (`bigos`, UID 1000) is locked and
not in sudo/wheel/docker; the first boot requires setting a lock-screen
passcode. The separate `admin` maintenance account is key-only SSH and is
disabled in `--profile=prod`. Root is locked.

## Partition layout

| Partition | Node | Holds |
|---|---|---|
| `BOOT` | `/dev/sda10` | ztOS uniLoader + mainline kernel + initramfs; current device image is kernel #27, with PCIe/Wi-Fi resume support |
| `RECOVERY` | `/dev/sda11` | stock TWRP 3.7.0_9-0, byte-identical to `stock/RECOVERY.img` |
| `USERDATA` | `/dev/sda25` | the Arch root, ext4, label `ZR_ARCH` |

Everything else, `EFS` included, is untouched. `stock/` holds verified dumps of
BOOT, RECOVERY, EFS, CPEFS, RADIO, DTB, DTBO, PARAM, MISC and the rest, each
compared against the device after reading.

## Getting back in when something breaks

Nothing here can leave the phone unbootable, and every layer has a way back:

1. **Arch does not come up** → the initramfs drops into a rescue shell with the
   same USB network: `telnet 172.16.42.1`, or `scripts/dev/psh.py 'command'`.
2. **The kernel hangs** → uniLoader's failsafe has already armed the cluster-1
   watchdog (30 s) and written `INFORM3 = recovery` into the PMU, so the reset
   comes up in TWRP, where `adb` works.
3. **Nothing on USB at all** → the boot stage's deadman resets the phone 600 s
   after boot unless `/run/zboot.hold` exists (the USB gadget unit creates it,
   so a healthy boot disarms it).
4. **TWRP itself is gone** → Download mode (Volume Down + Bixby + Power) is in
   the bootloader and cannot be overwritten; `stock/` has everything to put
   back with heimdall.

Arch is on `BOOT` and TWRP on `RECOVERY`, so: a normal power-on or
`systemctl reboot` lands in Arch, `reboot recovery` (or Volume Up + Bixby +
Power) lands in TWRP, and from TWRP a plain `adb reboot` comes back to Arch.
All three were tested on the device.

## Scripts

Everything runs unprivileged on the build host; nothing needs sudo.

| | |
|---|---|
| `scripts/build-device.sh <codename> [--boot-only] [--validate-only]` | standard device build: validates packaging, builds kernel/boot/rootfs → `out/<codename>/{boot.img,<codename>.img,SHA256SUMS,manifest.json}` |
| `scripts/build-boot.sh <name> [--fallback boot\|recovery] [--power] [--touch] [--cpufreq] [--gpu] [--decon] [--wlan] [--no-ufs] [--cmdline …]` | kernel + initramfs + uniLoader + Samsung boot image from `devices/samsung-starlte/{kernel,boot}/` → `out/<name>.img` |
| `scripts/validate-device.sh <codename>` | deviceinfo/device.toml agreement, patch queue headers + `git apply --check`, canonical config symbols, boot manifest, licence/provenance |
| `scripts/export-kernel-config.sh` | regenerate the deterministic canonical kernel config from a resolved config + `config-additions` |
| `scripts/build-arch-root.sh [size]` | Arch Linux ARM tarball → ext4 image labelled `ZR_ARCH` (fakeroot + `mke2fs -d`, no loop mount, no chroot) |
| `scripts/backup-starlte.sh [PARTITION...]` | save stock `BOOT`, `RECOVERY` and `EFS` (or named partitions) from TWRP to `stock/`, verified |
| `scripts/flash.sh BOOT\|RECOVERY <image>` | write a boot image from TWRP over adb, with readback verification |
| `scripts/flash-boot-from-arch.sh <image>` | write BOOT from the running Arch system, over the USB link |
| `scripts/pacman-proxy.py` | HTTP proxy on the host so the phone's pacman can reach a mirror over USB |
| `scripts/flash-from-rescue.sh <image>` | the same, from our own rescue shell when TWRP is not running |
| `scripts/flash-root-adb.sh [image]` | write the root image into `USERDATA` from TWRP over adb in verified, resumable 256 MiB chunks (production path) |
| `scripts/flash-root.sh [image]` | the same from the dev rescue shell over USB networking |
| `scripts/dev/psh.py 'command'` | run one command in the rescue shell (telnet over USB) |
| `scripts/dev/ssh-pw.py <user> <pw[,pw2]> <host> 'command'` | ssh with a password and `su`, without sshpass |
| `devices/samsung-starlte/kernel/dts/make-dts.py` | derive the starlte device tree from the S9+ one; every edit is asserted |
| `devices/samsung-starlte/boot/uniloader/0001-*.patch` | plain patch (not a Python mutator) for the uniLoader watchdog/fallback hook; `boot/boot-image.json` selects the fallback target |
| `devices/samsung-starlte/kernel/patches/0001..0024-*.patch` | ordered plain Linux 7.1 patch series (DECON/display, UFS, PCIe, touch, suspend, GPIO and driver imports) |

Build inputs live in `build/` (kernel tree, toolchain, busybox, the ALARM
tarball) and are not in the repository. The ALARM tarball's GPG signature was
verified against the Arch Linux ARM build key `68B3 537F 39A3 13B3 E574 D067
7719 3F15 2BDB E6A6`.

## Build switches

The canonical config `devices/samsung-starlte/kernel/config-postmarketos-exynos9810.aarch64`
and `config-additions` describe the production kernel; the device tree and
the kernel config are flipped together for bring-up images:

    scripts/build-boot.sh zboot-full2 --fallback recovery \
        --power --touch --cpufreq --gpu --decon --wlan

or use the standard device entry point:

    scripts/build-device.sh samsung-starlte

## What differs from the S9+ port it is built on

`devices/samsung-starlte/kernel/dts/make-dts.py` turns `exynos9810-star2lte.dts`
into the starlte tree and fails loudly if an upstream change moves anything it
edits:

* 4 GB of RAM, so the memory bank at `0x9_00000000` is removed (the S9+ has one
  more);
* battery: 3000 mAh, 4.35 V float, 1.5 A charge current (stock values);
* model and compatible strings;
* the panels the spec's phase 2 would need (GPU, touch, PMIC) start disabled and
  are switches, not edits;
* `--fallback` picks what the kernel arms as the next boot target before it
  touches anything risky.

## Wi-Fi

The radio works and scans; it needs its password once, on the phone:

    sudo zboot-wifi 'ZeroneLABS WIFI' '<password>'

That writes a hashed `wpa_supplicant-wlp1s0.conf`, enables
`wpa_supplicant@wlp1s0` and lets `systemd-networkd` take the DHCP lease
(`20-wlan.network`). The firmware is the phone's own, lifted from its VENDOR
partition — `nvram.txt_r02a_b2` names itself *"BCM4361B2 … for STAR1 KR"* — and
is built into the kernel image, so nothing is loaded from the root filesystem.

### With a desktop: NetworkManager owns Wi-Fi

Plasma's (and phosh's) Wi-Fi settings talk to NetworkManager, so with only
`wpa_supplicant@wlp1s0` running the radio is connected but invisible in the UI.
On the phone as it stands today Wi-Fi has been handed over:

    mv /etc/systemd/network/20-wlan.network{,.disabled} && networkctl reload
    systemctl disable --now wpa_supplicant@wlp1s0
    systemctl enable --now NetworkManager

`/etc/NetworkManager/conf.d/10-zboot.conf` keeps `usb0` unmanaged: the USB link
to the build host stays with systemd-networkd, whatever NetworkManager does.
A 64-hex PSK from the old `wpa_supplicant` file can be reused as
`wifi-sec.psk`, so the password need not be typed again. `zboot-wifi` is the
path for an image without a desktop.

The default target is `graphical.target`; Denial is the default session with Phosh as fallback (see [docs/PHOSH.md](docs/PHOSH.md)). Two
things greetd needs for that, both set on the phone by hand (greetd is not part
of the image build):

* `/etc/pam.d/greetd` carries `session optional pam_systemd.so type=wayland`
  before the `system-local-login` include. Without it the logind session is
  type `tty` and mutter exits with "Failed to find any matching session".
* `zboot-session` removes `/run/greetd.run` before restarting greetd, so the
  restart runs `[initial_session]` (a `user` class session) again rather than
  `[default_session]` (a `greeter` class one).

## Phosh session

`ztmetro/` was the original wlroots 0.20 compositor and Metro shell. It is
retired: images no longer build, install or start `ztmetro`/`ztmetro-session`.
The directory now only carries the hardware and system services that still
live there (`zrn-passcoded`, `zrnperfd`, sensors, modem, COR-U, splash, pinpad,
keyring and the PAM bridge).

The default session is Phosh 0.59 on Phoc, with Stevia as the OSK and the GNOME
session daemons. The lock screen authenticates against the bigOS passcode
vault through `pam_zrnpasscode.so`; first-boot provisioning and the dev seed
PIN (`2137`) are unchanged. `zboot-session` prints the current greetd command
and `zboot-session phosh` restarts cleanly into it. See
[docs/PHOSH.md](docs/PHOSH.md) for the migration status and remaining service
bridging work.

## ztOS SDK

Third-party apps in Python and Qt: [sdk/README.md](sdk/README.md). `ztos-sdk new NAME`
makes one, `ztos-sdk run` tries it on the laptop, and `ztos-sdk deploy` builds a single
aarch64 binary (a launcher with the app zipped onto it), installs it in the alarm user's
home and opens it in the shell. The phone needs `pyside6 qt6-wayland qt6-svg`
(`ztos-sdk doctor --fix`).

## Hyprland by touch

`zboot-session hyprland` starts Hyprland 0.56.2 with a touch setup; the files
are in `rootfs/home-alarm/.config/` (`hypr/hyprland.lua`, `waybar/`, `fuzzel/`)
and are copied to the shell user's `~/.config/` by hand.

| Gesture / button | Does |
|---|---|
| bottom edge, swipe up — or **Apps** | fuzzel launcher |
| left / right edge, swipe in | previous / next window (scrolling layout, one window per screen) |
| bottom edge, swipe sideways | switch workspace |
| three fingers, swipe down — or **X** | close the window |
| **Kbd** | show / hide squeekboard (`zboot-osk`) |

Gestures are [hyprgrass](https://github.com/horriblename/hyprgrass), built on
the phone in the shell user's `hyprgrass` checkout at commit `8e605468`, the one its
`hyprpm.toml` pins for Hyprland 0.56.2 (`meson setup build && ninja -C build`;
needs `glm`). The Arch Linux ARM `hyprland` package ships no `hyprpm`, so the
plugin is loaded by path with `hl.plugin.load()` and has to be rebuilt by hand
after a Hyprland update. Hyprland 0.56 reads `hyprland.lua`; the earlier
`hyprland.conf` is kept as `.bak`.

## Known issue: GPU job faults leave black patches

Under Plasma Mobile the kernel logs a Panfrost fault every few minutes
(`DATA_INVALID_FAULT`, `JOB_BUS_FAULT`, `Unhandled Page fault ... VA 0`, all
from plasmashell's `QSGRenderThread`). Each one leaves a black or garbled patch
that stays until the session restarts. Count them with:

    dmesg | grep -c -E "js fault|Unhandled Page fault|gpu sched timeout"

Rendering *is* accelerated (KWin reports `Mali-G72 MC18 (Panfrost)`, OpenGL
3.1); this is the same fault class the S9+ port documents. Tried so far, all
runtime-only and gone after a reboot:

| Setting | Result |
|---|---|
| `panfrost` `s9p_flush_reduction=N`, `s9p_g3d_pd` `always_on=Y`, devfreq pinned to 572 MHz | one more fault within about a minute |
| the above with devfreq pinned to 455 MHz (950 mV kept) | three more faults in about four minutes of use: no help, reverted |
| `PAN_MESA_DEBUG=sync` in `/etc/environment`, everything else at defaults | set on the phone, result pending |

Not tried yet: `panfrost.transparent_hugepage=0` (needs a new boot image).

Phosh bring-up: the earlier height-0 layer-shell failure does not reproduce
with Arch Linux ARM `phoc 0.59.0-2`; Phosh boots and runs on the S9. See
[docs/PHOSH.md](docs/PHOSH.md) for current status and follow-up work.

## Known issue: black spikes drawn by the panel

Separate from the GPU faults above. Jagged black spikes appear near the status
icons and the bottom edge; they are **not** in the frame handed to DECON
(compare a photo of the glass with a grab of the live scanout buffer, read out
of `/dev/mem` at the address in DECON's IDMA register `0x16071040`). Whatever
draws them sits after the framebuffer: DECON, DSC or the panel.

Under test: `s9p-decon` sends DCS sleep-in / sleep-out when the display blanks
and does not carry the panel's power-on sequence. `/etc/tmpfiles.d/zboot-panel.conf`
writes `N` to `/sys/module/s9p_decon/parameters/panel_sleep` at boot, so
blanking only sends display off / on. Whether that removes the spikes is not
confirmed yet. The cost is roughly 150 mW with the screen off.

## pacman without Wi-Fi

The USB link reaches the build host and nothing else. Rather than NAT (which
needs root on the host), run `scripts/pacman-proxy.py` there and use
`zboot-pacman` on the phone, which is `pacman` with `http_proxy` pointed at it.
The proxy is GET-only and refuses anything that is not an Arch Linux ARM mirror.

## Next steps

1. **Wi-Fi password**, as above — then the phone is self-sufficient.
2. **A desktop**: `pacman -S sway foot` or GNOME on Wayland. The port's S9+
   notes say `PAN_MAX_AFBC_PACKING_RATIO=0` is required in `/etc/environment`
   (already set) or glyphs show 16-pixel dashes, and that
   `LIBGL_ALWAYS_SOFTWARE` must not be set anywhere.
3. **The spec's phase 1 proper**: the two-entry menu, `zkeys`, and postmarketOS
   from the microSD card. The boot stage already picks its root by label and
   falls back, so the menu is the missing part.
4. **Power**: no CPU idle states (the S9+ port could not make PSCI
   `CPU_SUSPEND` resume), no suspend. Expect the phone to stay warm and drain
   on battery.
5. **Audio, camera, modem, Bluetooth**: not started anywhere on this SoC.
 
## License

* **ztOS Userspace & Applications** (`ztmetro/`, `os/`, `sdk/`, installer, and system daemons): Licensed under the [GNU General Public License v3.0 or later](LICENSE) (**GPL-3.0-or-later**).
* **Linux Kernel Drivers & Device Trees** (`power/`, `haptics/`, `third_party/`, kernel patches, and DTS files): Licensed under the [GNU General Public License v2.0 only](https://www.gnu.org/licenses/old-licenses/gpl-2.0.html) (**GPL-2.0-only**), conforming to upstream Linux kernel licensing terms.
