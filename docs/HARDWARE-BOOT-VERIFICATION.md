# Hardware boot verification — starlte (SM-G960F)

Date: 2026-12-27

The finalized shared driver/device tree boot image (25-patch series + patch
`0025` full starlte DTS + canonical config from
`devices/samsung-starlte/kernel/`) was built with `scripts/build-boot.sh` and
flashed to `BOOT` on the connected Galaxy S9. TWRP remained on `RECOVERY` as
the watchdog fallback.

## Image flashed

- Artifact: `out/ztos-boot.img`
- Size: 23,703,568 bytes
- SHA256: `0d598e309f52a0ee8de0f3263a6aaeb141df74fe344575a33b32e623ac0da1fb`
- Header: `ANDROID!`, page size 2048, `SEANDROIDENFORCE` trailer
- Fallback: `recovery` (INFORM3 `0x12345674`)
- Previous working image backed up to
  `/home/wrbl/.cache/phase4/ztos-boot-working-0d9ed702.img`
- Transfer and `BOOT` write verified by SHA256 readback on the phone.

## Post-boot checks (over USB SSH)

- Kernel: `Linux bigos 7.1.0-zboot #3 SMP PREEMPT Sun Dec 27 10:41:13 UTC 2026 aarch64`
- Device tree: `model=Samsung Galaxy S9 (SM-G960F)`,
  `compatible=samsung,starlte samsung,exynos9810`
- Root filesystem: `/dev/sda25 ext4 rw,noatime,errors=remount-ro` (UFS host
  `exynos9810-ufs 11120000.ufs` probed and linked)
- Display: `/dev/dri/by-path/platform-16030000.decon-card -> card2`;
  `s9p-decon` took over window 5/channel 0, `DECON scanout 1440x2960`,
  backlight `s9p-panel` max 511 / current brightness 235,
  brightness table 512 levels
- GPU: Panfrost initialized (`panfrost 17500000.gpu`, Mali-G72 id 0x6221,
  devfreq 572 MHz at boot, current 260 MHz), `renderD128` present
- Touch: `s6sy761` probed and registered as input device (`event2`)
- USB: gadget network `usb0` up; SSH/session traffic over USB working
- Wi-Fi: `brcmfmac 0000:01:00.0`, BCM4361/5 firmware loaded, `wlp1s0` up
- Power: `max170xx_battery` Full (99%), `max77705-charger` Charging
- CPU frequency: both clusters on `schedutil` (policy0/policy4 active)
- Filesystem encryption config: `CONFIG_FS_ENCRYPTION=y`
- Booted systemd state: `running`

## Known non-fatal messages observed

- `Initramfs unpacking failed: junk at the end of compressed archive` — the
  deliberate 20-byte empty-gzip ramdisk blob required by uniLoader (see
  `third_party/s9plus/scripts/build/build_uniloader.sh`).
- `s6sy761 ... Runtime PM usage count underflow!` warnings from the
  always-powered touch rail path; touch device still probes and reports.
- Vendor modem daemon `cbd` permission/sim-config messages from the existing
  stock-vendor layer; unchanged from the prior boot baseline.
