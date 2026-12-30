# USB modes

The S9 has one USB device controller. `bigos-usbd` is the single owner of the
configfs gadget (`usb_gadget/zboot`) and its UDC. A USB **profile** is a
declarative list of gadget functions:

| Profile | Functions | Description |
|---|---|---|
| `rescue` | NCM + ACM | Safe fallback: USB network + serial console |
| `default` | NCM + ACM + MTP | Boot default: network, serial console, MTP file transfer |
| `mtp` | ACM + MTP | MTP file transfer without NCM network |
| `tether` | NCM + ACM | Network-focused profile without MTP |

Every profile keeps the ACM serial console so a bad host-side mode choice still
leaves a serial way into the phone.

## Who switches profiles?

The profile manager **applies** the change, but it does not choose a mode on
its own except at boot:

- **At boot**, `bigos-usbd.service` reads `/var/lib/bigos/usb-mode` (default
  `default`) and applies it once.
- **The shell user** switches explicitly with `bigos-usb-mode set <profile>`.
  This is the same socket a future Settings > USB screen should call.
- **Root/admin** can call the same CLI with `sudo`; there is no raw configfs
  write surface for unprivileged users.
- On failure, `bigos-usbd` automatically rebuilds the `rescue` profile so the
  phone does not lose its USB network and serial console.
- A user-session helper, `bigos-usb-agent`, watches for a **USB host** (not
  just a charger) appearing. When the session is unlocked it sends a standard
  `org.freedesktop.Notifications` notification with action buttons:
  `File transfer + network` (`default`), `File transfer only` (`mtp`),
  `Network + serial only` (`rescue`) and `Keep current`. Tapping an action
  calls `bigos-usb-mode`'s socket, so `bigos-usbd` still performs the switch.
  The prompt is not shown while locked, action taps are refused while locked,
  and a timeout/dismissal leaves the current profile alone. After a profile
  change the agent suppresses re-prompting for a short window while the gadget
  re-enumerates.

The notification path works with the shipped Denial package's notification
server (no custom modal API is exposed by Denial). A true shell modal would
need a Denial-side plugin/API change.

## Lock and build-profile hardening

- MTP is a **lock-sensitive** function. `bigos-usbd` refuses to start or
  switch to a profile containing it while the shell session is locked or
  before `/var/lib/bigos/provisioned` exists. If the session locks while
  `default`/`mtp` is active, the daemon drops back to `rescue` (NCM + ACM) and
  restores the saved profile only after unlock. The saved choice is kept; the
  active downgrade is not overwritten.
- Lock state comes from logind's `LockedHint` for the shell user (via
  `bigos/session_lock.py`), with the legacy `bigos-locked` marker as an
  additional lock signal. Missing logind, no session, or a D-Bus error is
  treated as **locked** (fail closed), both in `bigos-usbd` and in
  `bigos-usb-agent`.
- Profiles carry a build-profile requirement in
  `bigos/usbmode.py:PROFILE_REQUIRES_BUILD`. Current user profiles are
  available in both `prod` and `dev`; future dev-only gadget modes (`adb`,
  raw mass storage, telnet helpers) must be marked `"dev"` and are rejected
  by `bigos-usbd` in prod images, independently of the CLI/UI. The
  build-profile gate is enforced by `bigos/tools/gates.py profile --profile prod`.
- `bigos-usb-mode set` also refuses lock-sensitive profiles while locked, so
  a shell-user process cannot bypass the notification prompt to expose MTP
  from the lock screen. `bigos-usbd` remains the only component touching
  configfs.

`bigos-usbd` listens on `/run/bigos-usb/control.sock` (owned
`root:<shell-gid>`, mode `0660`) and accepts only the allowlisted operations
`list`, `get` and `set` with a profile name from the table above. The CLI sends
one JSON line and prints the JSON reply.

## Commands

```sh
# Show current profile, saved profile and available profiles
bigos-usb-mode list

# Actual profile switch (all changes go through bigos-usbd)
bigos-usb-mode get
bigos-usb-mode set mtp
bigos-usb-mode set default
```

Switching profiles re-enumerates the USB device on the host. NCM keeps its
fixed MAC addresses, so the host's `bigos-phone` NetworkManager connection
reconnects when a profile with NCM is active. A profile without NCM (`mtp`)
still has the ACM serial console and TWRP recovery remains available.

## Lifecycle

For every profile switch, `bigos-usbd`:

1. unbinds the UDC and stops the previous FunctionFS responders (e.g.
   `bigos-mtpd`),
2. unmounts FunctionFS and removes the old configfs gadget,
3. builds the new gadget (NCM/ACM functions and, for MTP, mounts
   `functionfs mtp /dev/ffs-mtp` and starts `bigos-mtpd`),
4. waits for each FunctionFS daemon's ready marker before linking the function
   and binding the UDC,
5. writes `/var/lib/bigos/usb-mode` only after the new profile binds
   successfully; failures leave the old saved choice intact and try `rescue`.

The initramfs rescue gadget is separate: its NCM + ACM setup runs before
`switch_root`, and `bigos-usbd` tears down any inherited configfs gadget when it
starts in the root system.

## Profiles and Functions

`bigos/usbmode.py` holds the profile table. MTP is implemented in
`bigos/mtp.py` (see `docs/SANDBOX_FILES.md`); the `default` profile exposes
`Internal storage/Downloads` and manifest-driven
`Internal storage/Apps/<App>/<slot>` folders such as `Apps/Music/music`.
