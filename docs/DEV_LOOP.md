# Fast device-investigation loop (starlte, dev profile)

Development images are for debugging only and are never release/prod images.
The prod gates still forbid `NOPASSWD`, sshd, rescue tools and USB telnet.

## What the dev profile adds

- `profile=dev` in `/etc/bigos/profile`.
- Key-only SSH for the separate `admin` account (UID 1001): no passwords,
  `PasswordAuthentication no`, `PermitRootLogin no`, `AllowUsers admin`.
- Dev-only passwordless sudo for `admin`:
  `admin ALL=(ALL:ALL) NOPASSWD: ALL`. The prod branch still writes only the
  normal password-checked sudo rule.
- Optional first-boot seed (dev only, e.g. `pin:7391`) so a clean dev install
  provisions itself without a keypad; the shell lock screen still uses that
  PIN.
- A dev boot image built by the installer carries `bigos.profile=dev` on the
  kernel command line, enabling the initramfs USB rescue network/telnet on
  boot failures. The normal phone SSH path is the key-only admin account.

## Quick convert an existing starlte image

`build/dev/admin_ed25519{,.pub}` is the development key and
`build/dev/firstboot.seed` defaults to `pin:7391` (both are ignored by git).
Generate them once if missing:

```sh
mkdir -p build/dev
ssh-keygen -q -t ed25519 -N '' -C bigos-dev -f build/dev/admin_ed25519
printf 'pin:7391\n' > build/dev/firstboot.seed
chmod 600 build/dev/admin_ed25519 build/dev/firstboot.seed
```

Convert the already-built root image without another 45-minute pacman build:

```sh
./scripts/dev/make-starlte-dev-image.sh
# -> build/ztos/starlte/root-dev.img (profile dev, latest firstboot/hwguard fixes)
```

Flash `root-dev.img` to USERDATA from TWRP with
`./scripts/flash-root-adb.sh build/ztos/starlte/root-dev.img`. The existing
boot image (`out/ztos-boot.img`, with `CONFIG_COMPAT=y`) can be reused.

A full dev build from scratch also works:

```sh
python3 installer/ztos build --target starlte --profile=dev \
  --admin-key-file build/dev/admin_ed25519.pub \
  --firstboot-seed build/dev/firstboot.seed --user bigos --hostname bigos \
  --timezone Europe/Warsaw
```

## Host USB link

The phone's gadget brings up `usb0` at `172.16.42.1/24`; give the host side
`172.16.42.2/24` (needs sudo once per host USB connection):

```sh
./scripts/dev/phone-net.sh
```

## SSH, diagnostics and quick code pushes

```sh
./scripts/dev/phone-ssh.sh                 # interactive admin shell
./scripts/dev/phone-ssh.sh --root 'dmesg | tail -50'
./scripts/dev/phone-diag.sh                # saves build/dev/diag-*.txt

# native rebuild + install of ztmetro/apps on the phone, then restart greetd:
./scripts/dev/phone-push-ztmetro.sh
```

No image reflash is needed to iterate on ztmetro binaries or configs; use
`scp`/`phone-ssh.sh --root` for ad-hoc files and `phone-diag.sh` to inspect
failed units, modules, LEDs, power supplies and boot logs quickly.

To enter TWRP from SSH (once dev sudo works) without the key combo:

```sh
./scripts/dev/phone-reboot-twrp.sh
```

It uses `systemctl reboot --reboot-argument=recovery`, which the kernel's
`syscon-reboot-mode` writes to INFORM3 so the bootloader starts TWRP.
