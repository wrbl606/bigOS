# Real-hardware development loop (starlte, dev profile)

This is the runbook for agents and developers working on the real Galaxy S9
(SM-G960F, `starlte`). The goal is a fast edit → build → deploy → observe cycle
over USB SSH without rebuilding or reflashing an image for every change.

Development images are for debugging only and are never release/prod images.
Prod still forbids `NOPASSWD`, sshd, rescue tools and USB telnet. Keep
development exceptions behind the dev profile paths; `verify_floors.py` and
`audit_credentials.py` enforce this.

## Current dev setup

- Shell user: `bigos` (UID 1000, groups `video,input,audio`; no sudo/wheel).
- Maintenance account: `admin` (UID 1001, groups `video,input,audio`).
- Dev-only admin access: key-only SSH (`admin@172.16.42.1`) with
  `build/dev/admin_ed25519` and passwordless sudo. The key, its `.pub` and
  `build/dev/firstboot.seed` are local, git-ignored build inputs.
- Default dev first-boot seed: `pin:2137`; the shell lock screen uses PIN
  `2137`. Provisioning writes `/var/lib/bigos/provisioned`.
- Phone device is reachable once provisioned at `172.16.42.1/24`; the host
  USB gadget interface matches MAC `02:5a:42:00:00:02` (normally
  `enx025a42000002`) and should hold `172.16.42.2/24`.
- `stock/` holds verified stock partition backups (`BOOT`, `RECOVERY`, `EFS`,
  etc.). Never modify or delete them. They are required to flash safely and
  are git-ignored.
- Camera and fingerprint are intentionally unsupported for now; leave camera
  code/device work untouched. A missing `/dev/video0` and the amber Camera and
  Fingerprint rows in Devices are expected.

## Agent checklist

1. **Orient and check the link** (do not guess that the phone is up):

   ```sh
   cd /home/wrbl/Documents/Projects/bigOS
   git status --short
   ip -4 addr show enx025a42000002 | grep inet
   ping -c1 -W2 172.16.42.1
   ./scripts/dev/phone-ssh.sh 'uptime; id'
   ```

   If the host interface is missing or has no address, ask the user to run the
   sudo helper (the host lacks passwordless sudo):

   ```sh
   sudo ./scripts/dev/phone-net.sh
   ```

   The helper creates/updates the persistent NetworkManager connection
   `bigos-phone` and reloads NetworkManager. After a phone reboot or USB
   re-enumeration, wait ~15–30 s for the gadget to settle before retrying.

2. **Inspect state before changing anything**:

   ```sh
   ./scripts/dev/phone-diag.sh                 # -> build/dev/diag-*.txt
   ./scripts/dev/phone-ssh.sh --root 'systemctl --failed --no-pager'
   ./scripts/dev/phone-ssh.sh 'sudo -n journalctl -b -p warning --no-pager -o short-iso | tail -120'
   ```

   Also check the shell user's user units (see below); root's failed units and
   `bigos`'s failed user units are separate.

3. **Make and test the change locally**, then deploy only what is needed. Most
   shell/binary/config iterations need no image rebuild or reflash.

4. **Verify on the phone**, checking both system and `bigos` user services,
   relevant hardware paths, and logs. UI changes should be confirmed visually
   (the user can eyeball the phone, or use the shell's control socket).

5. **If the change belongs in the image** (kernel, packages, rootfs overlay,
   installer logic), update the source tree, regenerate/reflash when requested,
   and rebuild dev artifacts so they do not silently drift from live patches.

6. **Run gates before committing** (see the end of this document).

## Host setup (once)

Generate the dev key and seed if missing:

```sh
mkdir -p build/dev
ssh-keygen -q -t ed25519 -N '' -C bigos-dev -f build/dev/admin_ed25519
printf 'pin:2137\n' > build/dev/firstboot.seed
chmod 600 build/dev/admin_ed25519 build/dev/firstboot.seed
```

Convert an existing starlte root image to a dev image:

```sh
./scripts/dev/make-starlte-dev-image.sh
# -> build/ztos/starlte/root-dev.img (profile dev, key-only admin SSH,
#    dev-only NOPASSWD sudo, PIN seed, firstboot/hwguard/splash/pinpad fixes)
```

`make-starlte-dev-image.sh` copies only the files it explicitly lists and does
not rebuild packages. After changing overlays, packages, or live-patched files,
either extend that script or rebuild the image; treat `root-dev.img` as a
snapshot, not an automatically synced live system.

A full dev build from scratch also works (use a code-on-incus container for
image/kernel builds where practical; the host has limited build capability):

```sh
python3 installer/ztos build --target starlte --profile=dev \
  --admin-key-file build/dev/admin_ed25519.pub \
  --firstboot-seed build/dev/firstboot.seed --user bigos --hostname bigos \
  --timezone Europe/Warsaw
```

### Boot image and profile

Device `profile=dev` lives in `/etc/bigos/profile` of the dev root image and
enables admin SSH, dev-only NOPASSWD sudo and the seed. The boot image carries
`bigos.profile=dev` on the kernel command line only to enable the initramfs
USB rescue network/telnet on boot failures. The existing
`out/ztos-boot.img` (with `CONFIG_COMPAT=y`, required so shipped
Bluetooth/generated modules match) is normally reused while iterating; the
full installer names a dev boot image `out/ztos-boot-dev.img` when it builds
one.

## Host USB link

The phone's gadget brings up `usb0` at `172.16.42.1/24`. Give the host side
`172.16.42.2/24` with the helper above. It prefers a persistent NetworkManager
profile (`bigos-phone`), so it normally survives phone reboots and replugs; if
the address disappears, rerun `sudo ./scripts/dev/phone-net.sh`.

## SSH, diagnostics and fast deploys

```sh
./scripts/dev/phone-ssh.sh                     # interactive admin shell
./scripts/dev/phone-ssh.sh 'uptime; id'
./scripts/dev/phone-ssh.sh --root 'dmesg | tail -50'
./scripts/dev/phone-diag.sh                    # snapshot -> build/dev/diag-*.txt
```

`--root` wraps the whole command in one `sudo -n sh -c '...'`, so commands
separated by `;`, `&&` or pipes all run as root. Single-quote the whole remote
command on the host so remote `$` variables expand on the phone, not locally.
Without `--root`, run each privileged segment explicitly with `sudo -n` (or
use `--root`).

### Build and deploy the sandboxed Updates app
```sh
MINISIGN=/path/to/minisign ./scripts/dev/phone-push-updates.sh
```
Builds the arm64 Flutter app natively on the phone using the arm64 Flutter SDK
at `/home/bigos/flutter`, signs on the host with `build/dev/app_ed25519`, deploys
`bigos-updated`, and installs `com.bigos.updates` with `bigos-appctl`. See
`docs/UPDATER.md` for the update channel and daemon protocol.

### Rebuild and install the shell/apps natively on the phone

No image rebuild is needed; the phone has the aarch64 toolchain and headers:

```sh
./scripts/dev/phone-push-ztmetro.sh
```

This tars `ztmetro/` into `$HOME/bigos-dev/ztmetro` on the phone, runs
`make -j"$(nproc)"`, installs with `sudo -n make install`, and restarts
`greetd`. Restarting `greetd` ends the current shell session and starts a new
one; wait a few seconds before querying user units. Use `--no-restart` when
only a helper binary is being replaced.

For a single binary, avoid a full rebuild/install cycle:

```sh
tar cf - -C ztmetro --exclude=ref . | ./scripts/dev/phone-ssh.sh '
set -e
D=$HOME/bigos-dev/ztmetro
mkdir -p "$D"
tar xf - -C "$D"
cd "$D"
make -j"$(nproc)" devices/ztdevices
sudo -n install -m755 devices/ztdevices /usr/local/bin/ztdevices
'
```

The shell, apps and helpers live under `/usr/local/bin` (for example
`ztmetro`, `ztsettings`, `ztdevices`). `make install` also installs units and
data; use it when those change.

### Patch configs/files on the live phone

Copy to `/tmp` (scp or tar over SSH) and install as root:

```sh
scp -i build/dev/admin_ed25519 -o IdentitiesOnly=yes \
  -o StrictHostKeyChecking=no -o UserKnownHostsFile=/dev/null \
  local-file admin@172.16.42.1:/tmp/
./scripts/dev/phone-ssh.sh --root \
  'install -Dm644 /tmp/local-file /etc/...'
```

For systemd unit changes, follow with `systemctl daemon-reload` and restart or
reload only the affected unit. For `/etc/fstab` changes, verify with
`systemctl --failed` (and clean up stale failed units with
`systemctl reset-failed <unit>`).

The phone RTC can be skewed relative to the host (it has shown Dec 20 while
the host is Dec 25); tar may print “time stamp … in the future” warnings. They
are harmless; use `scp` for packages/files when convenient.

### Live package dependencies

Add runtime packages to `devices/samsung-starlte/packages.txt` for image
builds. For live debugging you can install a matching Arch Linux ARM package
with `sudo -n pacman -U --noconfirm /tmp/<pkg>.tar.xz` (download it on the host
first; a mirror redirect or TLS certificate warning is easier to handle on the
host than on the phone). Example: PipeWire's speaker crossover/AGC
filter-chain requires `lsp-plugins-ladspa` (plus its `ladspa` dependency) for
`/usr/lib/ladspa/lsp-plugins-ladspa.so`. Without it PipeWire fails its
mandatory filter-chain module.

The starlte microphone filter configs
(`60-s9-microphone.conf.disabled`, `61-s9-microphone-agc.conf.disabled`) are
disabled because the prebuilt `snd-zrn-abox` module does not implement
capture (`hw:ZrnAbox,2` does not exist) and enabling them prevents PipeWire
from starting. Do not re-enable them until capture is implemented.

## Inspecting the running phone

### System and user services

```sh
./scripts/dev/phone-ssh.sh --root '
systemctl --failed --no-pager
systemctl is-active bigos-firstboot greetd zrn-passcoded
cat /etc/bigos/profile
zrn-passcode status
'
```

`bigos`'s session runs user services (`pipewire`, `wireplumber`,
`pipewire-pulse`, `bigos-mediad`, etc.). Query them with the user bus
environment explicitly:

```sh
./scripts/dev/phone-ssh.sh '
sudo -n -u bigos env \
  XDG_RUNTIME_DIR=/run/user/1000 \
  DBUS_SESSION_BUS_ADDRESS=unix:path=/run/user/1000/bus \
  systemctl --user --failed --no-pager
sudo -n -u bigos env \
  XDG_RUNTIME_DIR=/run/user/1000 \
  DBUS_SESSION_BUS_ADDRESS=unix:path=/run/user/1000/bus \
  systemctl --user is-active pipewire pipewire-pulse wireplumber bigos-mediad
'
```

`bigos-mediad` is scoped to the shell user (`ConditionUser=bigos`); the admin
account's user manager must not try to own `/run/bigos`.

### Hardware and module checks

```sh
./scripts/dev/phone-ssh.sh '
for p in /sys/class/leds/white:torch /dev/video0 /dev/umts_ipc0 \
  /proc/asound/ZrnAbox /proc/asound/card0 /sys/class/backlight/s9p-panel \
  /sys/class/bluetooth/hci0 /sys/class/net/wlp1s0 \
  /sys/class/power_supply/max170xx_battery \
  /sys/class/power_supply/max77705-charger \
  /sys/devices/system/cpu/cpu2/cpuidle /sys/module/zrn_cpuidle \
  /sys/module/zrn_flash /sys/module/zrn_haptic /sys/module/zrn_led; do
  [ -e "$p" ] && echo "OK $p" || echo "MISSING $p"
done
'
```

Flashlight hardware path: `/sys/class/leds/white:torch/brightness` (module
`zrn-flash`, loaded by `/etc/modules-load.d/zrn-flash.conf`). Writing `1`
turns the LED on and `0` off; `ztmetro`'s quick-action checks `access(...,
W_OK)`, and both `admin` and `bigos` are in `video` and can write it. If the
quick action is disabled, first check `systemctl is-active
systemd-modules-load` / whether `zrn_flash` is loaded and whether the hwguard
ordering cycle was reintroduced.

Audio diagnostics:

```sh
./scripts/dev/phone-ssh.sh --root '
cat /proc/asound/cards
ls -l /dev/snd
pacman -Q lsp-plugins-ladspa ladspa
'
./scripts/dev/phone-ssh.sh '
sudo -n -u bigos env \
  XDG_RUNTIME_DIR=/run/user/1000 \
  DBUS_SESSION_BUS_ADDRESS=unix:path=/run/user/1000/bus \
  wpctl status
'
```

Devices app path check note: CPU idle-state directories are on CPU2/CPU3
(`cpu0` has no `cpuidle` directory) and `/sys/module/zrn_cpuidle` exists; the
Devices check accepts either. `zrn-cpuidle` logging “not enabled until
`zrn-cpuidle keep`” is expected in normal operation.

### Logs and UI checks

```sh
./scripts/dev/phone-ssh.sh --root 'journalctl -b -u zrn-cpuidle --no-pager -o short-iso | tail -60'
./scripts/dev/phone-ssh.sh --root 'journalctl -b -u pipewire -u wireplumber --no-pager | tail -60'
```

For scripted UI interaction, `ztmetro` listens on `/run/user/1000/ztmetro.ctl`
(commands such as `screen on`, `tap x y`, `down/move/up`, `launch`; see
`scripts/dev/swipemeasure.sh` and `scripts/dev/rec3.sh`). For visual changes,
confirm with the user or capture screenshots into `build/shots/`. Never assume
a UI change is verified just because the process is active.

## Entering TWRP and flashing images

Only do this when a major phone write is intended and authorized; ask the user
first if it is not already part of the requested work. Hardware recovery combo
is Volume Up + Bixby + Power.

From dev SSH, once admin sudo works:

```sh
./scripts/dev/phone-reboot-twrp.sh
# Wait for adb to see recovery:
adb devices
adb get-state   # expect: recovery
```

The script uses `systemctl reboot --reboot-argument=recovery`; the kernel's
`syscon-reboot-mode` writes INFORM3 so the bootloader starts TWRP from
RECOVERY. Verify `adb get-state` is `recovery` before flashing.

Flash a root image from TWRP over adb (verified, idempotent chunks):

```sh
./scripts/flash-root-adb.sh build/ztos/starlte/root-dev.img
```

Then either reboot (`adb reboot`) or flash BOOT if the boot image changed. A
clean first boot can take a minute; wait, then reconnect over SSH (rerun the
host helper if the USB link has no address). Root flashes erase USERDATA on a
fresh install; real-device user data is not valuable here, but confirm intent.

## Verification gates and commit hygiene

Run from the repository root:

```sh
python3 -m unittest discover -s tests
python3 bigos/tools/verify_floors.py
python3 bigos/tools/audit_credentials.py
python3 bigos/tools/gates.py device
python3 bigos/tools/gates.py profile --profile prod
git diff --check
```

Expected: tests pass, `credential audit: clean`, and the gates report `ok`.
Dev-only NOPASSWD is allowed only through the dev-profile image path; prod
gates must continue to reject `NOPASSWD`, sshd, rescue tools and USB telnet.

## Known pitfalls

- The phone's USB gadget can re-enumerate on reboot; host IP may disappear.
  Wait for it to settle, then run `sudo ./scripts/dev/phone-net.sh` on the host.
- Do not use shell constructs after `sudo -n` assuming they stay privileged;
  use `phone-ssh.sh --root` (which now wraps in one `sudo -n sh -c`).
- User systemd commands need `XDG_RUNTIME_DIR=/run/user/1000` and
  `DBUS_SESSION_BUS_ADDRESS=unix:path=/run/user/1000/bus`; run them as `bigos`
  with `sudo -n -u bigos env ...`.
- Restarting `greetd` resets the shell session and user services; wait before
  checking status. `zrn-passcoded` and `/var/lib/bigos/provisioned` should stay
  healthy.
- Do not reintroduce the old `binder` `/dev/binderfs` fstab line; the kernel
  has no binderfs (Waydroid was dropped), so `dev-binderfs.mount` fails.
- Missing-module log lines from `systemd-modules-load` for optional modules
  (for example `crypto_user`, `i2c_dev`, `zrn_score`) can occur without
  breaking core hardware; verify the specific needed module by checking
  `/sys/module/<name>` before treating it as fatal.
- `root-dev.img` is not automatically updated by live patches or package
  changes. Rebuild/extend it before flashing so a clean install reproduces the
  current working dev state.
- Do not touch camera support or `stock/` backups during unrelated work.
