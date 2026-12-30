# bigOS system services

Hardware and session services used by bigOS images. The Denial shell lives
outside this directory; these are the small standalone daemons and boot helpers
that the image builds from source:

| Component | Installed as | Role |
| --- | --- | --- |
| `perfd/` | `zrnperfd` | CPU/GPU boost, thermal/power policy, background-app tickle, audio priority |
| `passcoded/` | `zrn-passcoded`, `zrn-passcode`, `pam_zrnpasscode.so` | Lock-screen passcode vault and PAM bridge |
| `keyring/` | `zrn-keyring` | Keyring unlock/change helper for the passcode vault |
| `sensord/` | `ztoscsf-sensord` | Sensor hub service, brightness and rotation decisions |
| `modemd/` | `ztoscorenetworkingd` | Modem/radio state and call-audio control |
| `coru/` | `ztoscoru` | Component supervisor/recovery coordinator |
| `splash/` | `ztos-splash` | Framebuffer boot splash and splash hand-off |
| `pinpad/` | `ztos-pinpad` | Touch pinpad used by first-boot provisioning |

Build and install inside the image (or natively on the phone):

```sh
make -C services/system
sudo make -C services/system install-system
```
