# SPDX-License-Identifier: GPL-2.0-or-later
"""Building ztOS: an Arch Linux ARM system made into ztOS, then a disk.

Everything runs unprivileged. The system is put together inside a user
namespace (`unshare --map-auto --map-root-user`): there, files can belong to
root and the other system users, and an aarch64 chroot runs through the
host's qemu-user binfmt handler. The disk images are made in the same
namespace (mke2fs -d, mtools), so nothing is ever mounted for real.
"""
from __future__ import annotations

import os
import platform
import re
import shlex
import shutil
import subprocess
import sys
import time
import tomllib
from dataclasses import dataclass
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]          # the repository
OS = ROOT / "os"
WORK = ROOT / "build" / "ztos"
# The base system each architecture starts from: Arch Linux ARM's root
# tarball for the phones, Arch Linux's bootstrap tarball for PCs (its files
# sit under root.x86_64/).
TARBALLS = {
    "aarch64": (ROOT / "build" / "alarm.tar.gz",
                "http://os.archlinuxarm.org/os/ArchLinuxARM-aarch64-latest.tar.gz"),
    "x86_64": (ROOT / "build" / "archlinux-bootstrap-x86_64.tar.zst",
               "https://geo.mirror.pkgbuild.com/iso/latest/archlinux-bootstrap-x86_64.tar.zst"),
}
TARBALL, TARBALL_URL = TARBALLS["aarch64"]
PKGCACHE = ROOT / "build" / "pkg-cache"
# Arch's edk2-aarch64 package; the Nix development shell exports ZTOS_EDK2
# with the same QEMU_EFI.fd from nixpkgs.
EDK2 = Path(os.environ.get("ZTOS_EDK2", "/usr/share/edk2/aarch64"))


class Fail(Exception):
    pass


@dataclass
class Settings:
    target: str = "qemu"            # qemu | starlte | gsi (the generic system alone, as a tarball)
    user: str = "bigos"             # shell user (UID 1000), never sudo/wheel/docker
    admin_user: str = "admin"       # separate key-only maintenance account
    password: str | None = None     # explicit dev-only shell password; prod sets passcode in firstboot
    hostname: str = "bigos"
    timezone: str = "UTC"
    size_gb: int = 10               # the root filesystem
    fresh: bool = False             # start from the tarball again
    arch: str = ""                  # the GSI's: aarch64 (default) or x86_64; a device's is its own
    profile: str = "prod"           # prod (default) | dev (arms rescue tools + USB telnet)
    admin_key: str = ""             # SSH public key for the admin account (never a private key)
    admin_key_file: str = ""        # or file containing that one public key
    firstboot_seed: str = ""        # dev-only CI seed passcode file ("pin:1234")

    def resolved_admin_key(self) -> str:
        key = (self.admin_key or "").strip()
        if self.admin_key_file:
            key = Path(self.admin_key_file).read_text().strip()
        return key

    def validate(self) -> None:
        if self.profile not in ("dev", "prod"):
            raise Fail("profile must be dev or prod")
        if not re.fullmatch(r"[a-z_][a-z0-9_-]{0,30}", self.user or ""):
            raise Fail("shell user name must be lower-case letters, digits, - and _")
        if self.user in ("root", "admin", "zerone", "toor", "alarm", "daemon", "bin", "nobody"):
            raise Fail(f"forbidden shell account name {self.user!r}")
        if not re.fullmatch(r"[a-z_][a-z0-9_-]{0,30}", self.admin_user or ""):
            raise Fail("admin user name must be lower-case letters, digits, - and _")
        if self.admin_user in ("root", self.user, "zerone", "alarm"):
            raise Fail("admin account must be separate from shell user and not a default name")
        if self.password is not None:
            if self.profile != "dev":
                raise Fail("--password is dev-only; prod images force passcode creation on first boot")
            if len(self.password) < 8 or self.password.lower() in {
                "zerone", "toor", "alarm", "root", "password", "bigos", "ztos", "12345678",
            }:
                raise Fail("explicit dev password is too weak or a known default")
        key = self.resolved_admin_key()
        if key:
            if "\n" in key or "PRIVATE KEY" in key:
                raise Fail("--admin-key takes exactly one SSH public key (never a private key)")
            if not re.match(r"^(ssh-(ed25519|rsa|dss)|ecdsa-sha2-nistp(256|384|521)|sk-ssh-ed25519@openssh\.com)\s+\S+", key):
                raise Fail("--admin-key is not an SSH public key")
        if self.firstboot_seed:
            if self.profile != "dev":
                raise Fail("--firstboot-seed is only allowed in --profile=dev")
            seed = Path(self.firstboot_seed).read_text().strip()
            value = seed.split(":", 1)[1] if ":" in seed else seed
            if len(value) < 4 or not re.fullmatch(r"[\x21-\x7e]+", value):
                raise Fail("firstboot seed must be a non-trivial PIN/passphrase")

    @property
    def machine(self) -> str:
        """The architecture: a property of the device (ARCHES), aarch64 unless named."""
        return ARCHES.get(self.target) or self.arch or "aarch64"

    @property
    def tarball(self) -> Path:
        return TARBALLS[self.machine][0]

    @property
    def dir(self) -> Path:
        return WORK / self.target


# the zrn-sdk an image carries; a change here is a change to what apps run on
ZRN_SDK_COMMIT = "93341760775f0f4fea048b895e11402ae952e487"


def say(*words):
    print("ztos:", *words, flush=True)


# a target's device layer (devices/<dir>/: manifest, layer.sh, packages.txt);
# the GSI has none (design/ztOSIAL.md)
DEVICES = {"starlte": "samsung-starlte", "qemu": "qemu-virt", "fujitsu-tablet": "fujitsu-arrows-tab"}
# each device's architecture (aarch64 when not named here)
ARCHES = {"fujitsu-tablet": "x86_64"}
# targets whose system is handed over as a tarball of the root (a PC's
# subvolume) rather than an ext4 image
TAR_TARGETS = ("gsi", "fujitsu-tablet")


def device_codename(target: str) -> str:
    """Codename used by signed update manifests for a build target."""
    dev = DEVICES.get(target)
    if dev:
        path = ROOT / "devices" / dev / "device.toml"
        if path.exists():
            try:
                return tomllib.loads(path.read_text()).get("device", {}).get("codename", dev)
            except tomllib.TOMLDecodeError:
                pass
        return dev
    return target


def gsi_name(arch: str = "aarch64") -> str:
    return f"ztos-gsi-{gsi_version()}-{arch}.tar.zst"


def gsi_version() -> str:
    """0.2.0 for "0.2.0-BETA-1": the GSI's version is the release without its stage."""
    return (ROOT / "VERSION").read_text().split()[0].split("-")[0]


def packages(target: str, profile: str = "prod") -> list:
    names = []
    paths = [OS / "packages" / "common", OS / "packages" / "gnome-apps"]
    if profile == "dev":
        paths.append(OS / "packages" / "dev")
    if target in DEVICES:
        paths.append(ROOT / "devices" / DEVICES[target] / "packages.txt")
    for path in paths:
        if path.exists():
            for line in path.read_text().splitlines():
                line = line.split("#", 1)[0].strip()
                if line:
                    names.append(line)
    return names


def check_host(arch: str = "aarch64"):
    """What building needs on this computer."""
    missing = []
    for tool in ("unshare", "newuidmap", "bsdtar", "mkfs.fat", "mcopy", "mmd", "sfdisk", "python3", "xz"):
        if shutil.which(tool) is None:
            missing.append(tool)
    if not Path("/usr/bin/mke2fs").exists() and not Path("/usr/sbin/mke2fs").exists():
        missing.append("mke2fs (e2fsprogs)")
    host = {"arm64": "aarch64", "amd64": "x86_64"}.get(platform.machine(), platform.machine())
    if host != arch and not Path(f"/proc/sys/fs/binfmt_misc/qemu-{arch}").exists():
        missing.append(f"qemu-user-static + qemu-user-static-binfmt (to run {arch} programs)")
    user = os.environ.get("USER", "")
    subuid = Path("/etc/subuid").read_text() if Path("/etc/subuid").exists() else ""
    if os.geteuid() != 0 and not re.search(rf"^{re.escape(user)}:", subuid, re.M):
        missing.append(f"a /etc/subuid range for {user} (usermod --add-subuids 100000-165535 {user})")
    if missing:
        advice = [
            "this computer is missing what building bigOS needs:",
            *("  " + item for item in missing),
            "",
            "On Arch Linux:",
            "  sudo pacman -S --needed util-linux libarchive dosfstools mtools e2fsprogs \\",
            "      qemu-user-static qemu-user-static-binfmt",
            "On Debian / Ubuntu:",
            "  sudo apt-get install -y uidmap libarchive-tools mtools dosfstools e2fsprogs \\",
            "      qemu-user-static binfmt-support xz-utils zstd cpio",
            "",
            "aarch64 binfmt must be registered at /proc/sys/fs/binfmt_misc/qemu-aarch64:",
            "  sudo systemctl restart systemd-binfmt",
            "  # containers without systemd as PID 1:",
            "  sudo scripts/dev/setup-binfmt-aarch64.sh",
            "",
            "On Ubuntu 24.04+ if unprivileged user namespaces are restricted:",
            "  echo 'kernel.apparmor_restrict_unprivileged_userns=0' | sudo tee /etc/sysctl.d/90-bigos-userns.conf",
            "  sudo sysctl --system",
            "  # or run the build as root: sudo python3 installer/ztos build ...",
            "Docs: installer/README.md (#what-you-need-starting-from-scratch-configuration)",
        ]
        raise Fail("\n".join(advice))


def fetch_tarball(arch: str = "aarch64"):
    TARBALL, TARBALL_URL = TARBALLS[arch]
    if TARBALL.exists() and TARBALL.stat().st_size > 100_000_000:
        return
    say(f"downloading {'Arch Linux ARM' if arch == 'aarch64' else 'Arch Linux'} ({TARBALL_URL})")
    TARBALL.parent.mkdir(parents=True, exist_ok=True)
    tmp = TARBALL.with_suffix(".part")
    subprocess.run(["curl", "-L", "--fail", "-o", str(tmp), TARBALL_URL], check=True)
    tmp.replace(TARBALL)


def floors_env() -> str:
    """Package floor list passed to the build namespace (name min_version)."""
    data = tomllib.loads((ROOT / "packaging" / "floors.toml").read_text())
    return "\n".join(f"{name} {version}" for name, version in data.get("packages", {}).items())


# The work inside the namespace, as root there. Each "step" line is what the
# installer shows; everything else goes to the log.
STAGE = r'''
set -eu
step() { echo "STEP $*"; }
R=$ROOTFS
umask 022
# Files from the source tree belong to whoever checked it out. cp -a would
# carry that owner into the root, and onto every directory an overlay shares
# with it (/, /usr, /etc, /etc/systemd/system...): sshd then refuses keys
# ("bad ownership or modes for directory /usr"). Under a user namespace the
# checkout's owner is root there, so only a build run as real root showed it;
# copies into the root keep modes and times, never the owner.
cpin() { cp -a --no-preserve=ownership "$@"; }
# Everything outside /home and /var must be root's: a directory another user
# owns is a way into root's files. Checked before the root is packed.
fix_root_owned() {
	# Overlay copies can carry the checkout owner when the build runs as real
	# root (without a user namespace): normalize everything outside the
	# user/volatile trees to root before the ownership gate.
	find "$R" -xdev \( -path "$R/home" -o -path "$R/var" -o -path "$R/run" -o -path "$R/tmp" \
		-o -path "$R/proc" -o -path "$R/sys" -o -path "$R/dev" \) -prune \
		-o -exec chown -h 0:0 {} + 2>/dev/null || true
	# chown clears setuid bits on Linux. Restore the system helpers that must
	# stay setuid (sudo/su for admin, polkit/dbus launch helpers).
	for f in "$R/usr/bin/sudo" "$R/usr/bin/su" \
		"$R/usr/lib/polkit-1/polkit-agent-helper-1" \
		"$R/usr/lib/dbus-1.0/dbus-daemon-launch-helper"; do
		[ -f "$f" ] && chmod 4755 "$f" 2>/dev/null || true
	done
}
check_root_owned() {
	fix_root_owned
	bad=$(find "$R" -xdev \( -path "$R/home" -o -path "$R/var" -o -path "$R/run" -o -path "$R/tmp" \
		-o -path "$R/proc" -o -path "$R/sys" -o -path "$R/dev" \) -prune -o -type d ! -uid 0 -print | head -20)
	if [ -n "$bad" ]; then
		echo "these directories are not root's (outside /home and /var):" >&2
		printf '%s\n' "$bad" | sed "s|^$R|  |" >&2
		exit 1
	fi
}

# A run stopped half way through the unpack leaves etc/arch-release without
# the rest (no var/lib/pacman): only a mark written after the whole tarball
# counts as unpacked.
if [ "$FRESH" = 1 ] || [ ! -e "$R/.ztos-unpacked" ]; then
	rm -rf "$R"; mkdir -p "$R"
	if [ "$ARCH" = aarch64 ]; then
		step "unpacking Arch Linux ARM"
		bsdtar -xpf "$TARBALL" -C "$R" --no-xattrs --no-acls --no-fflags
	else
		step "unpacking Arch Linux ($ARCH)"
		bsdtar -xpf "$TARBALL" -C "$R" --no-xattrs --no-acls --no-fflags --strip-components 1
		# the bootstrap tarball has every mirror commented out: this computer's
		# own (an Arch Linux host's are near it), else a few worldwide ones
		if [ "$(uname -m)" = "$ARCH" ] && grep -q '^Server' /etc/pacman.d/mirrorlist 2>/dev/null; then
			grep '^Server' /etc/pacman.d/mirrorlist > "$R/etc/pacman.d/mirrorlist"
		else
		printf 'Server = %s/$repo/os/$arch\n' https://geo.mirror.pkgbuild.com https://mirror.rackspace.com/archlinux \
			https://mirrors.kernel.org/archlinux https://mirror.pkgbuild.com > "$R/etc/pacman.d/mirrorlist"
		fi
		# a slow mirror is waited for, not dropped half way through a signature
		sed -i 's/^#\?DisableDownloadTimeout/DisableDownloadTimeout/' "$R/etc/pacman.conf"
		grep -q '^DisableDownloadTimeout' "$R/etc/pacman.conf" || sed -i '/^\[options\]/a DisableDownloadTimeout' "$R/etc/pacman.conf"
		sed -i 's/^#\?ParallelDownloads.*/ParallelDownloads = 5/' "$R/etc/pacman.conf"
	fi
	touch "$R/.ztos-unpacked"
fi

mount --bind "$R" "$R"
mount --rbind /dev "$R/dev"
mount -t proc proc "$R/proc"
mount -t tmpfs tmpfs "$R/tmp"
mkdir -p "$PKGCACHE" "$R/var/cache/pacman/pkg"
mount --bind "$PKGCACHE" "$R/var/cache/pacman/pkg"
rm -f "$R/etc/resolv.conf"; cp -L /etc/resolv.conf "$R/etc/resolv.conf"
ch() { chroot "$R" /usr/bin/env -i PATH=/usr/local/sbin:/usr/local/bin:/usr/bin HOME=/root LANG=C.UTF-8 "$@"; }
P="pacman --disable-sandbox --noconfirm"
# bigOS uses only Arch's official core and extra repositories.  Arch Linux
# ARM's tarball enables [alarm] and [aur] by default; remove both so a build
# can never resolve an AUR/community package by accident.
for repo in alarm aur; do
	awk -v header="[$repo]" '
		/^\[/ { skip = ($0 == header) }
		!skip { print }
	' "$R/etc/pacman.conf" > "$R/etc/pacman.conf.new"
	mv "$R/etc/pacman.conf.new" "$R/etc/pacman.conf"
done
rm -f "$R/var/lib/pacman/sync/alarm.db" "$R/var/lib/pacman/sync/aur.db"

if [ "$TARGET" = starlte ]; then
	# the kernel is ztOS's own boot image there, never a package
	sed -i 's/^#\?IgnorePkg *=.*/IgnorePkg   = linux-aarch64 linux-aarch64-headers/' "$R/etc/pacman.conf"
fi

step "setting up package signing keys"
KEYRING=archlinuxarm; [ "$ARCH" = aarch64 ] || KEYRING=archlinux
ch sh -c "pacman-key --init && pacman-key --populate $KEYRING" > /dev/null

step "updating the base system"
ch $P -Syu

step "installing ztOS's packages (this is the long part)"
ch $P -S --needed $PACKAGES

step "checking packages come only from official repositories (no AUR)"
cat > "$R/tmp/bigos-check-official.sh" <<'OFFICIAL'
#!/bin/sh
set -eu
pacman -Qq | LC_ALL=C sort > /tmp/bigos-installed.txt
pacman -Sl core extra | awk '{print $2}' | LC_ALL=C sort -u > /tmp/bigos-official.txt
comm -23 /tmp/bigos-installed.txt /tmp/bigos-official.txt > /tmp/bigos-nonofficial.txt
if [ -s /tmp/bigos-nonofficial.txt ]; then
	echo "packages outside core/extra are forbidden (AUR/alarm/foreign):" >&2
	cat /tmp/bigos-nonofficial.txt >&2
	exit 1
fi
rm -f /tmp/bigos-installed.txt /tmp/bigos-official.txt /tmp/bigos-nonofficial.txt
OFFICIAL
chmod 755 "$R/tmp/bigos-check-official.sh"
ch /tmp/bigos-check-official.sh
rm -f "$R/tmp/bigos-check-official.sh"

step "checking security package floors (CVE gates)"
FLOORFILE=/tmp/bigos-floors.txt
printf '%s\n' "$FLOORS" > "$FLOORFILE"
while read -r fname fmin; do
	[ -n "$fname" ] || continue
	fhave=$(ch pacman -Q "$fname" 2>/dev/null | awk '{print $2}')
	if [ -z "$fhave" ]; then
		echo "missing required package $fname" >&2; exit 1
	fi
	fcmp=$(ch vercmp "$fhave" "$fmin")
	if [ "$fcmp" -lt 0 ]; then
		echo "package floor violated: $fname $fhave < $fmin" >&2; exit 1
	fi
	echo "floor ok: $fname $fhave >= $fmin"
done < "$FLOORFILE"
rm -f "$FLOORFILE"

step "removing the other desktops (Denial is the shell)"
for p in sddm gdm lightdm hyprland plasma-workspace kwin weston sway; do
	ch pacman -Qq "$p" > /dev/null 2>&1 && ch $P -Rns "$p" || true
done

# before Denial: the shell links libztos-ial
step "installing ztOSIAL (the hardware interfaces)"
rm -rf "$R/usr/src/ztos-ial"; mkdir -p "$R/usr/src"
cpin "$SRC/ial" "$R/usr/src/ztos-ial"
sed -i "s/\"version\": \"[^\"]*\"/\"version\": \"$GSIVERSION\"/" "$R/usr/src/ztos-ial/gsi.json"
ch sh -c 'cd /usr/src/ztos-ial && make clean >/dev/null 2>&1; make && make install PREFIX=/usr'
rm -rf "$R/usr/src/ztos-ial"

step "building bigOS system services"
rm -rf "$R/usr/src/bigos-services"; mkdir -p "$R/usr/src"
cpin "$SRC/services/system" "$R/usr/src/bigos-services"
ch sh -c 'cd /usr/src/bigos-services && make clean >/dev/null 2>&1; make -j"$(nproc)" install-system'
ch sh -c 'cd /usr/src/bigos-services && make clean >/dev/null 2>&1' || true
# Sources are build-only; keep them out of shipped images.
rm -rf "$R/usr/src/bigos-services"
rmdir "$R/usr/src" 2>/dev/null || true

step "installing bigOS security spine (no default credentials)"
rm -rf "$R/usr/local/lib/bigos"; mkdir -p "$R/usr/local/lib/bigos"
cpin "$SRC/bigos/." "$R/usr/local/lib/bigos/"
find "$R/usr/local/lib/bigos" -name '__pycache__' -type d -prune -exec rm -rf {} +
install -Dm644 "$SRC/packaging/floors.toml" "$R/usr/share/bigos/floors.toml"

step "adding ztOS's files"
cpin "$SRC/os/overlay/." "$R/"
cpin "$SRC/rootfs/overlay/." "$R/"         # every phone's: USB link, session, memory and fs recovery
# Rust media broker (source in services/mediad); built off-device because the
# image build does not carry a Rust cross toolchain.
[ -x "$SRC/prebuilts/mediad/bigos-mediad" ] || { echo "missing prebuilts/mediad/bigos-mediad" >&2; exit 1; }
install -Dm755 "$SRC/prebuilts/mediad/bigos-mediad" "$R/usr/local/lib/bigos/bin/bigos-mediad"
# os-release from VERSION, so About and `cat /etc/os-release` say this release
ZTOSVERSION=$(tr -d ' \n' < "$SRC/VERSION")
sed -i -e "s/^PRETTY_NAME=.*/PRETTY_NAME=\"ztOS $ZTOSVERSION\"/" \
	-e "s/^VERSION=.*/VERSION=\"$ZTOSVERSION\"/" -e "s/^VERSION_ID=.*/VERSION_ID=\"$ZTOSVERSION\"/" \
	-e "s/^BUILD_ID=.*/BUILD_ID=\"${ZTOSVERSION#*-}\"/" "$R/etc/os-release"
# the wallpapers and ringtones: scripts/pack-media.sh
if [ -f "$SRC/prebuilts/ztos-media/ztos-media.tar.xz.partaa" ]; then
	cat "$SRC"/prebuilts/ztos-media/ztos-media.tar.xz.part* | tar -C "$R" --no-same-owner -xJf -
else
	echo "WARNING: no prebuilts/ztos-media: this image has no wallpapers or ringtones (run scripts/pack-media.sh)" >&2
fi
ch update-desktop-database /usr/share/applications

DEVICE_UNITS=
if [ "$TARGET" != gsi ]; then
	. "$DEVSRC/layer.sh"
	if [ -f "$DEVSRC/device.toml" ]; then
		install -Dm644 "$DEVSRC/device.toml" "$R/vendor/ztos/device.toml"
	fi
	for f in graphics-quirks.env driver-guards.toml; do
		[ -f "$DEVSRC/$f" ] && install -Dm644 "$DEVSRC/$f" "$R/vendor/ztos/$f"
	done
	# Device kernel packaging metadata (patch queue/config/boot manifest) is
	# kept under the device tree; copy it for in-image inspection only.
	if [ -d "$DEVSRC/kernel/patches" ]; then
		install -d "$R/vendor/ztos/kernel"
		cp -a "$DEVSRC/kernel/." "$R/vendor/ztos/kernel/"
	fi
fi
install -d "$R/usr/local/share/fonts/selawik"
install -m644 "$SRC"/os/fonts/selawik/*.ttf "$R/usr/local/share/fonts/selawik/"
ch fc-cache -f > /dev/null 2>&1 || true

if [ "$TARGET" != gsi ]; then	# the GSI has no user: its device layer's installer makes one
step "provisioning three-tier identities (zero default passwords)"
# Remove any legacy/default accounts and every bundled authorized_keys first.
for old in alarm zerone; do
	if ch id "$old" > /dev/null 2>&1; then
		ch userdel -r "$old" > /dev/null 2>&1 || ch userdel "$old" || true
	fi
done
find "$R" -type f -name authorized_keys -delete 2>/dev/null || true

# Tier 2: shell user UID 1000, never in sudo/wheel/docker, locked at build time.
if ! ch id "$USERNAME" > /dev/null 2>&1; then
	ch useradd -m -u 1000 -U -G video,audio,input -s /bin/bash "$USERNAME"
fi
# Tier 1: separate maintenance account (admin), key-only SSH, no docker group.
if ! ch id "$ADMIN_USER" > /dev/null 2>&1; then
	ch useradd -m -u 1001 -U -G video,audio,input -s /bin/bash "$ADMIN_USER"
fi
ch passwd -l root > /dev/null
ch passwd -l "$ADMIN_USER" > /dev/null
if [ -n "$PASSWORD" ]; then
	# Explicit --profile=dev password only; firstboot passcode still gates the shell.
	printf '%s:%s\n' "$USERNAME" "$PASSWORD" | ch chpasswd
else
	ch passwd -l "$USERNAME" > /dev/null
fi
# The shell user is deliberately not granted sudo; only the admin account has
# normal password-checked sudo with tty tickets and a short timeout.
if [ "$PROFILE" = dev ]; then
	# Development images: the key-only admin SSH login may run hardware
	# diagnostics without a second interactive password. Never written to prod.
	install -Dm440 /dev/stdin "$R/etc/sudoers.d/10-admin" <<SUDO
Defaults tty_tickets
Defaults timestamp_timeout=5
$ADMIN_USER ALL=(ALL:ALL) NOPASSWD: ALL
SUDO
else
	install -Dm440 /dev/stdin "$R/etc/sudoers.d/10-admin" <<SUDO
Defaults tty_tickets
Defaults timestamp_timeout=5
$ADMIN_USER ALL=(ALL:ALL) ALL
SUDO
fi
chmod 440 "$R"/etc/sudoers.d/* 2>/dev/null || true
# Provision the admin authorized key only when explicitly requested by the build.
KEYPROV=false
if [ -n "$ADMIN_KEY" ]; then
	KEYPROV=true
	AHOME=$(ch getent passwd "$ADMIN_USER" | cut -d: -f6)
	AUID=$(ch id -u "$ADMIN_USER")
	AGID=$(ch id -g "$ADMIN_USER")
	install -d -m 700 -o "$AUID" -g "$AGID" "$R$AHOME/.ssh"
	printf '%s\n' "$ADMIN_KEY" > "$R$AHOME/.ssh/authorized_keys"
	chmod 600 "$R$AHOME/.ssh/authorized_keys"
	chown "$AUID:$AGID" "$R$AHOME/.ssh/authorized_keys"
	install -Dm644 /dev/stdin "$R/etc/ssh/sshd_config.d/20-bigos-allow.conf" <<SSHALLOW
AllowUsers $ADMIN_USER
SSHALLOW
fi
# bigOS account contract and ztOS compatibility shim for the shell user only.
install -Dm644 /dev/stdin "$R/etc/bigos/accounts.toml" <<ACCOUNTS
schema = 1
[shell]
name = "$USERNAME"
uid = 1000
gid = 1000
home = "/home/$USERNAME"
groups = ["video", "audio", "input"]
sudo = false
wheel = false
password = "locked"
[admin]
name = "$ADMIN_USER"
uid = 1001
gid = 1001
home = "/home/$ADMIN_USER"
groups = ["video", "audio", "input"]
ssh = "key-only"
password = "locked"
key_provisioned = $KEYPROV
[apps]
base_uid = 20000
[apps.ids]
ACCOUNTS
install -Dm644 /dev/stdin "$R/etc/bigos/profile" <<PROFILE
$PROFILE
PROFILE
if [ -n "$FIRSTBOOT_SEED" ]; then
	printf '%s\n' "$FIRSTBOOT_SEED" | install -Dm600 /dev/stdin "$R/etc/bigos/firstboot.seed"
fi
# The one place legacy helpers read the shell user; ztos-user-dropins writes
# greetd, polkit and systemd user drop-ins from it.
install -Dm644 /dev/stdin "$R/etc/ztos/user.conf" <<USERCONF
ZTOS_USER=$USERNAME
ZTOS_UID=$(ch id -u "$USERNAME")
ZTOS_GID=$(ch id -g "$USERNAME")
ZTOS_HOME=$(ch getent passwd "$USERNAME" | cut -d: -f6)
USERCONF
ch /usr/local/sbin/ztos-user-dropins > /dev/null
fi

step "time, language and name"
echo "$HOSTNAME" > "$R/etc/hostname"
ln -sf "/usr/share/zoneinfo/$TIMEZONE" "$R/etc/localtime"
sed -i 's/^#\(en_US.UTF-8 UTF-8\)/\1/' "$R/etc/locale.gen"
ch locale-gen > /dev/null
echo LANG=en_US.UTF-8 > "$R/etc/locale.conf"
: > "$R/etc/machine-id"

step "turning on ztOS's services and profile gates"
# (systemd-resolved: names; NetworkManager hands it each network's DNS)
# (systemd-pstore: the kernel log of a crash or hang is kept in /var/lib/systemd/pstore)
# (zrnperfd: the CPU and GPU clocks from ztOSIAL's Perf1; without it the
# GPU rests at its lowest step and the shell lags)
for u in greetd NetworkManager systemd-resolved systemd-pstore ztos-pstore-keep ztoscoru \
		ztos-iald zrnperfd zrn-passcoded bigos-firstboot bigos-hwguard bigos-updated \
		bigos-app-policy; do
	ch systemctl enable "$u" > /dev/null 2>&1 || true
done
# User units for the shell session; enable them globally, but only for the
# shell user (not the admin account's user manager, which cannot access
# /run/bigos and must not run a second audio effects chain).
for unit in bigos-mediad ztos-soundd; do
	ch systemctl --global enable "$unit.service" > /dev/null 2>&1 || true
	mkdir -p "$R/etc/systemd/user/default.target.wants" \
		"$R/etc/systemd/user/$unit.service.d"
	ln -sf "../$unit.service" "$R/etc/systemd/user/default.target.wants/$unit.service"
	install -Dm644 /dev/stdin "$R/etc/systemd/user/$unit.service.d/10-user.conf" <<UNIT
[Unit]
ConditionUser=$USERNAME
UNIT
done
# USB mode prompt: shell-user session notification service.
for unit in bigos-usb-agent; do
	ch systemctl --global enable "$unit.service" > /dev/null 2>&1 || true
	mkdir -p "$R/etc/systemd/user/default.target.wants" \
		"$R/etc/systemd/user/$unit.service.d"
	ln -sf "../$unit.service" "$R/etc/systemd/user/default.target.wants/$unit.service"
	install -Dm644 /dev/stdin "$R/etc/systemd/user/$unit.service.d/10-user.conf" <<UNIT
[Unit]
ConditionUser=$USERNAME
UNIT
done
# /run/bigos is the host-only broker/worker socket directory (group-writable by
# the shell user; app UIDs are not members).
install -Dm644 /dev/stdin "$R/etc/tmpfiles.d/bigos.conf" <<TMPFILES
d /run/bigos 0770 root $USERNAME -
d /run/bigos/app 0770 root $USERNAME -
d /run/bigos-updates 0755 root root -
d /var/lib/bigos 0755 root root -
d /var/lib/bigos/apps 0711 root root -
d /var/lib/bigos/mediad 0700 $USERNAME $USERNAME -
d /var/lib/bigos/updates 0755 root root -
TMPFILES
for u in systemd-networkd getty@tty1; do
	ch systemctl disable "$u" > /dev/null 2>&1 || true
done
if [ "$PROFILE" = dev ] && [ -n "$ADMIN_KEY" ]; then
	ch systemctl enable sshd > /dev/null 2>&1 || true
else
	# Password SDK/rescue is never reachable; in prod sshd is disabled and masked.
	ch systemctl disable sshd > /dev/null 2>&1 || true
	rm -f "$R/etc/systemd/system/multi-user.target.wants/sshd.service"
	if [ "$PROFILE" = prod ]; then
		ln -sf /dev/null "$R/etc/systemd/system/sshd.service"
	fi
fi
for u in $DEVICE_UNITS; do
	ch systemctl enable "$u" > /dev/null 2>&1 || echo "(no $u)"
done
# the GSI's services a device has no use for (a PC has no S9 clocks)
for u in ${DEVICE_OFF:-}; do
	ch systemctl disable "$u" > /dev/null 2>&1 || true
done

step "tidying up"
rm -f "$R/etc/resolv.conf"; ln -sf /run/systemd/resolve/stub-resolv.conf "$R/etc/resolv.conf"
rm -rf "$R/tmp/"* "$R/var/log/pacman.log"
rm -f "$R/var/lib/pacman/sync/alarm.db" "$R/var/lib/pacman/sync/aur.db"
install -d "$R/etc/ztos" "$R/etc/bigos"
echo ztos > "$R/etc/ztos/built"
date -u +%Y-%m-%dT%H:%MZ >> "$R/etc/ztos/built"
printf '%s\n' "$DEVICE_CODENAME" > "$R/etc/bigos/device"
printf '%s\n' "$ZTO_VERSION" > "$R/etc/bigos/version"
# Preinstalled signed app bundles (built by scripts/build-flutter-apps.sh).
if [ -n "${BIGOS_UPDATE_PUBKEY:-}" ] && [ -f "$BIGOS_UPDATE_PUBKEY" ]; then
	install -Dm644 "$BIGOS_UPDATE_PUBKEY" "$R/etc/bigos/update-keys/$(basename "$BIGOS_UPDATE_PUBKEY")"
fi
if [ -n "${BIGOS_APP_PUBKEY:-}" ] && [ -f "$BIGOS_APP_PUBKEY" ]; then
	install -Dm644 "$BIGOS_APP_PUBKEY" "$R/etc/bigos/trusted-keys/$(basename "$BIGOS_APP_PUBKEY")"
fi
if [ -n "${BIGOS_PREINSTALL_APPS:-}" ] && [ -d "$BIGOS_PREINSTALL_APPS" ]; then
	install -d "$R/usr/lib/bigos/apps"
	# Per-app state dirs are 0700; the parent only needs traversal (0711).
	install -d -m 0711 "$R/var/lib/bigos/apps"
	for appdir in "$BIGOS_PREINSTALL_APPS"/*; do
		[ -d "$appdir" ] || continue
		[ -f "$appdir/manifest.json" ] && [ -f "$appdir/manifest.json.minisig" ] || continue
		app_id=$(basename "$appdir")
		case "$app_id" in *[!a-z0-9._-]*|.*) echo "invalid app bundle $app_id" >&2; exit 1;; esac
		cpin "$appdir" "$R/usr/lib/bigos/apps/$app_id"
		find "$R/usr/lib/bigos/apps/$app_id" -type d -exec chmod 555 {} +
		find "$R/usr/lib/bigos/apps/$app_id" -type f -perm /111 -exec chmod 555 {} +
		find "$R/usr/lib/bigos/apps/$app_id" -type f ! -perm /111 -exec chmod 444 {} +
		ch python3 - "$app_id" <<'PYAPP'
import json, os, shutil, sys
sys.path.insert(0, '/usr/local/lib')
from bigos import accounts, manifest as manifest_mod, paths
aid = sys.argv[1]
uid = accounts.allocate_app_uid(aid)
accounts.ensure_app_user(aid, uid)
state = accounts.state_dir(aid)
state.mkdir(parents=True, exist_ok=True)
os.chown(state, uid, uid)
os.chmod(state, 0o700)
bundle = f'/usr/lib/bigos/apps/{aid}'
man = json.load(open(f'{bundle}/manifest.json'))
man_parsed = manifest_mod.load_manifest(f'{bundle}/manifest.json', bundle_dir=bundle)
shell_uid = accounts.shell_uid()
shell_gid = accounts.shell_gid()
for slot in man.get('files', []):
    slot_dir = paths.under('/', f"{paths.APP_FILES}/{aid}/{slot['id']}")
    app_files_dir = slot_dir.parent.parent
    for directory in (app_files_dir, slot_dir.parent, slot_dir):
        directory.mkdir(parents=True, exist_ok=True)
        os.chown(directory, 0, 0) if directory == app_files_dir else os.chown(directory, shell_uid, shell_gid)
        os.chmod(directory, 0o755)
dropin = paths.under('/', f'etc/systemd/system/bigos-app@{aid}.service.d/user.conf')
dropin.parent.mkdir(parents=True, exist_ok=True)
needs_bus = bool(man_parsed.dbus_session_talk or man_parsed.own_names)
lines = []
if needs_bus:
    lines += ['[Unit]', f'Requires=bigos-dbus-proxy@{aid}.service',
              f'After=bigos-dbus-proxy@{aid}.service', '']
lines += ['[Service]', f'User={uid}', f'Group={uid}',
          f'RuntimeDirectory=bigos-app-{aid}', 'RuntimeDirectoryMode=0700']
if 'display.window' in man.get('capabilities', []):
    lines.append(f'BindPaths=/run/user/{shell_uid}/wayland-0:/run/bigos-app-{aid}/wayland-0')
if any(cap in man.get('capabilities', []) for cap in ('audio.playback', 'audio.capture', 'microphone')):
    lines.append(f'BindPaths=/run/user/{shell_uid}/pipewire-0:/run/bigos-app-{aid}/pipewire-0')
if needs_bus:
    lines.append(f'BindPaths=/run/bigos-proxy-{aid}/session.sock:/run/bigos-app-{aid}/xdg-session.sock')
dropin.write_text('\n'.join(lines) + '\n')
os.chmod(dropin, 0o644)
# signed bundle metadata -> local XDG app list and icons
for src_rel, dst_rel, suffixes in (
        ('share/applications', 'usr/local/share/applications', ('.desktop',)),
        ('share/icons', 'usr/local/share/icons', ('.svg', '.png'))):
    src_root = f'{bundle}/{src_rel}'
    if not os.path.isdir(src_root):
        continue
    for dirpath, _dirs, files in os.walk(src_root):
        for name in files:
            if not name.endswith(suffixes):
                continue
            src = os.path.join(dirpath, name)
            rel = os.path.relpath(src, src_root)
            dst = paths.under('/', f'{dst_rel}/{rel}')
            dst.parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(src, dst)
            os.chown(dst, 0, 0)
            os.chmod(dst, 0o644)
PYAPP
	done
fi

step "applying bigOS launcher policy"
ch /usr/local/bin/bigos-app-policy sync --root / > /dev/null
ch update-desktop-database /usr/share/applications /usr/local/share/applications > /dev/null 2>&1 || true

if [ "$OUTPUT" = tar ]; then
	if [ "$TARGET" = gsi ]; then
		# the kernel and its modules are each phone's (its device layer): not the GSI's
		for k in linux-aarch64 linux; do
			if ch pacman -Qq $k > /dev/null 2>&1; then
				ch pacman --noconfirm -Rdd $k > /dev/null
			fi
		done
		rm -f "$R/etc/ztos/user.conf"
		step "packing the GSI"
	else
		step "packing the system (a tarball of its root)"
	fi
	umount -l "$R/var/cache/pacman/pkg" 2>/dev/null || true
	umount -l "$R/tmp" "$R/proc" 2>/dev/null || true
	umount -lR "$R/dev" 2>/dev/null || true
	umount -l "$R" 2>/dev/null || true
	check_root_owned
	rm -f "$GSITAR"
	bsdtar --zstd -cpf "$GSITAR" -C "$R" .
	echo STAGE-OK
	exit 0
fi

step "writing the system image"
# Re-arm first boot even when building from a previously used root tree.
# The image filesystem is smaller than the phone's USERDATA partition.
if [ "$TARGET" = starlte ]; then
	touch "$R/etc/zboot-firstboot"
fi
umount -l "$R/var/cache/pacman/pkg" 2>/dev/null || true
umount -l "$R/tmp" "$R/proc" 2>/dev/null || true
umount -lR "$R/dev" 2>/dev/null || true
umount -l "$R" 2>/dev/null || true
check_root_owned
rm -f "$ROOTIMG"
"$MKE2FS" -q -t ext4 -L "$LABEL" -m 1 -O ^orphan_file -d "$R" "$ROOTIMG" "${SIZE}G"
echo STAGE-OK
'''


def run_stage(s: Settings, log: Path) -> None:
    """The system, built in the namespace; its steps shown as they go."""
    s.dir.mkdir(parents=True, exist_ok=True)
    stage_dir = s.dir / "stage"
    stage_dir.mkdir(parents=True, exist_ok=True)
    mke2fs = "/usr/bin/mke2fs" if Path("/usr/bin/mke2fs").exists() else "/usr/sbin/mke2fs"
    env = {
        "ROOTFS": str(s.dir / "root"), "SRC": str(ROOT), "STAGEDIR": str(stage_dir),
        "TARGET": s.target, "ARCH": s.machine, "TARBALL": str(s.tarball),
        "OUTPUT": "tar" if s.target in TAR_TARGETS else "ext4", "PACKAGES": " ".join(packages(s.target, s.profile)), "USERNAME": s.user,
        "ADMIN_USER": s.admin_user, "ADMIN_KEY": s.resolved_admin_key(), "PROFILE": s.profile,
        "FLOORS": floors_env(), "PASSWORD": s.password or "", "HOSTNAME": s.hostname,
        "FIRSTBOOT_SEED": (Path(s.firstboot_seed).read_text().strip() if s.firstboot_seed else ""),
        "TIMEZONE": s.timezone, "FRESH": "1" if s.fresh else "0",
        "ROOTIMG": str(s.dir / "root.img"), "SIZE": str(s.size_gb), "MKE2FS": mke2fs,
        "LABEL": "ZR_ARCH" if s.target == "starlte" else "ztos-root",
        "PKGCACHE": str(PKGCACHE),
        "DEVDIR": DEVICES.get(s.target, ""), "GSIVERSION": gsi_version(), "ZRNSDK": ZRN_SDK_COMMIT,
        # the device layer: devices/<dir> here; after the repository split, a
        # checkout of the device's own repository (ZTOS_DEVICE=<path>)
        "DEVSRC": os.environ.get("ZTOS_DEVICE") or str(ROOT / "devices" / DEVICES.get(s.target, "none")),
        "DEVROOT": os.environ.get("ZTOS_DEVICE") or str(ROOT),
        "GSITAR": str(output(s)),
        "DEVICE_CODENAME": device_codename(s.target),
        "ZTO_VERSION": (ROOT / "VERSION").read_text().strip(),
        "BIGOS_PREINSTALL_APPS": os.environ.get("BIGOS_PREINSTALL_APPS", ""),
        "BIGOS_UPDATE_PUBKEY": os.environ.get("BIGOS_UPDATE_PUBKEY", ""),
        "BIGOS_APP_PUBKEY": os.environ.get("BIGOS_APP_PUBKEY", ""),
        "PATH": os.environ.get("PATH", "/usr/bin"),
    }
    script = s.dir / "stage.sh"
    script.write_text(STAGE)
    started = time.monotonic()
    total_pkgs = 0
    pkg_idx = 0
    in_progress = False
    with open(log, "w") as out:
        unshare_cmd = ["unshare", "--mount", "--fork", "--pid"] if os.geteuid() == 0 else [
            "unshare", "--map-auto", "--map-root-user", "--mount", "--fork", "--pid"
        ]
        proc = subprocess.Popen([*unshare_cmd, "sh", str(script)], env=env, stdout=subprocess.PIPE,
                                stderr=subprocess.STDOUT, text=True, bufsize=1)
        ok = False
        for line in proc.stdout:
            out.write(line)
            out.flush()
            if line.startswith("STEP "):
                if in_progress:
                    print()
                    in_progress = False
                minutes = (time.monotonic() - started) / 60
                say(f"[{minutes:4.1f} min] {line[5:].strip()}")
                total_pkgs = 0
                pkg_idx = 0
            elif line.strip() == "STAGE-OK":
                ok = True
            else:
                m = re.search(r"Packages \((\d+)\)", line)
                if m:
                    total_pkgs = int(m.group(1))
                    pkg_idx = 0
                elif line.startswith("installing "):
                    pkg_name = line[11:].rstrip(".\n")
                    pkg_idx += 1
                    pct = int((pkg_idx / total_pkgs) * 100) if total_pkgs > 0 else 0
                    bar_len = 16
                    filled = int(bar_len * pct / 100)
                    bar = "█" * filled + "░" * (bar_len - filled)
                    minutes = (time.monotonic() - started) / 60
                    status = f"[{bar}] {pct:3d}% ({pkg_idx}/{total_pkgs}) installing {pkg_name}"
                    print(f"\rztos: [{minutes:4.1f} min] {status[:60]:<60}", end="", flush=True)
                    in_progress = True
                elif " downloading...\n" in line:
                    dl_name = line.split()[0] if line.split() else ""
                    minutes = (time.monotonic() - started) / 60
                    status = f"downloading {dl_name}"
                    print(f"\rztos: [{minutes:4.1f} min] {status[:60]:<60}", end="", flush=True)
                    in_progress = True
                elif (line.startswith("cc ") or line.startswith("gcc ") or line.startswith("CC ") or
                      line.startswith("GEN ") or " -o " in line):
                    words = line.split()
                    target = words[-1] if words else ""
                    minutes = (time.monotonic() - started) / 60
                    status = f"compiling {target}"
                    print(f"\rztos: [{minutes:4.1f} min] {status[:60]:<60}", end="", flush=True)
                    in_progress = True
        if in_progress:
            print()
        proc.wait()
    if proc.returncode != 0 or not ok:
        tail = "".join(log.read_text().splitlines(True)[-25:])
        raise Fail(f"building the system failed (the whole log: {log}):\n{tail}")


def make_qemu_disk(s: Settings) -> Path:
    """A GPT disk, as a PC or a phone has: an EFI system partition with
    systemd-boot and the kernel, and the ztOS root."""
    rootimg, esp = s.dir / "root.img", s.dir / "esp.img"
    boot = s.dir / "stage" / "boot"
    kernel, initrd, boot_efi = boot / "Image", boot / "initramfs.img", boot / "BOOTAA64.EFI"
    for need in (kernel, initrd, boot_efi):
        if not need.exists():
            raise Fail(f"the build left no {need.name} (see the log)")
    say("writing the boot partition (systemd-boot)")
    esp.unlink(missing_ok=True)
    subprocess.run(["truncate", "-s", "256M", str(esp)], check=True)
    subprocess.run(["mkfs.fat", "-F", "32", "-n", "ZTOS-ESP", str(esp)], check=True, stdout=subprocess.DEVNULL)
    m = ["-i", str(esp)]
    for d in ("::/EFI", "::/EFI/BOOT", "::/loader", "::/loader/entries", "::/ztos"):
        subprocess.run(["mmd", *m, d], check=True)
    loader = s.dir / "loader.conf"
    loader.write_text("default ztos.conf\ntimeout 0\nconsole-mode keep\n")
    entry = s.dir / "ztos.conf"
    entry.write_text("title ztOS\nlinux /ztos/Image\ninitrd /ztos/initramfs.img\n"
                     "options root=PARTLABEL=ztos-root rw quiet loglevel=3 console=ttyAMA0 console=tty1\n")
    for src, dst in ((boot_efi, "::/EFI/BOOT/BOOTAA64.EFI"), (loader, "::/loader/loader.conf"),
                     (entry, "::/loader/entries/ztos.conf"), (kernel, "::/ztos/Image"),
                     (initrd, "::/ztos/initramfs.img")):
        subprocess.run(["mcopy", *m, str(src), dst], check=True)
    say("putting the disk together")
    disk = s.dir / "ztos-qemu.img"
    mib = 1024 * 1024
    esp_size, root_size = esp.stat().st_size, rootimg.stat().st_size
    total = mib + esp_size + root_size + mib
    disk.unlink(missing_ok=True)
    subprocess.run(["truncate", "-s", str(total), str(disk)], check=True)
    layout = (f"label: gpt\n"
              f"start=2048, size={esp_size // 512}, type=C12A7328-F81F-11D2-BA4B-00A0C93EC93B, name=ztos-esp\n"
              f"start={2048 + esp_size // 512}, size={root_size // 512}, "
              f"type=B921B045-1DF0-41C3-AF44-4C6F280D3FAE, name=ztos-root\n")
    subprocess.run(["sfdisk", "-q", str(disk)], input=layout, text=True, check=True)
    subprocess.run(["dd", f"if={esp}", f"of={disk}", "bs=1M", f"seek=1", "conv=notrunc,sparse", "status=none"],
                   check=True)
    subprocess.run(["dd", f"if={rootimg}", f"of={disk}", "bs=1M", f"seek={1 + esp_size // mib}",
                    "conv=notrunc,sparse", "status=none"], check=True)
    esp.unlink()
    return disk


def output(s: Settings) -> Path:
    """What a build leaves: the GSI or a PC's root as a tarball, else root.img."""
    if s.target == "gsi":
        return s.dir / gsi_name(s.machine)
    if s.target in TAR_TARGETS:
        return s.dir / f"ztos-{s.target}-{gsi_version()}-{s.machine}.tar.zst"
    return s.dir / "root.img"


def verify_built_root(s: Settings) -> None:
    """Run image security gates on the staged root before trusting the build."""
    if s.target == "gsi":
        return
    root = s.dir / "root"
    if not root.exists():
        return
    sys.path.insert(0, str(ROOT))
    from bigos.tools import verify_floors
    errors = verify_floors.check_image(root)
    if errors:
        raise Fail("security image gates failed:\n  " + "\n  ".join(errors))


def build(s: Settings) -> Path:
    s.validate()
    rootimg = output(s)
    if rootimg.exists() and not s.fresh:
        # Reusing a built image to install it does not need the host build
        # prerequisites (bsdtar, mtools, qemu-user binfmt): only the installer
        # that flashes it does.
        say(f"using existing system image: {rootimg}")
    else:
        check_host(s.machine)
        fetch_tarball(s.machine)
        log = s.dir / "build.log"
        say(f"building ztOS for {s.target} (profile: {s.profile}, log: {log})")
        run_stage(s, log)
        verify_built_root(s)
    if s.target in TAR_TARGETS:
        tarball = rootimg
        digest = subprocess.run(["sha256sum", tarball.name], cwd=s.dir, check=True,
                                capture_output=True, text=True).stdout
        (s.dir / (tarball.name + ".sha256")).write_text(digest)
        say(f"ready: {tarball} ({tarball.stat().st_size // (1024 ** 2)} MB)" +
            (", the GSI for ztConflo (--gsi)" if s.target == "gsi" else
             ": installer/ztos install --target fujitsu-tablet puts it in a btrfs subvolume"))
        return tarball
    if s.target == "qemu":
        disk = make_qemu_disk(s)
        (s.dir / "root.img").unlink(missing_ok=True)
        say(f"ready: {disk} ({disk.stat().st_size // (1024 ** 3)} GB)")
        return disk
    image = s.dir / "root.img"
    say(f"ready: {image} (the root filesystem, for USERDATA)")
    return image
