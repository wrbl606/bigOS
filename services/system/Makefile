# bigOS system daemons and boot helpers.
#
# These are the hardware/session services that remain after the old shell
# and its apps were retired. They are built inside the image (or natively on
# the phone for development) and installed into /usr/local and /etc.

CFLAGS ?= -O2 -g
WARN = -std=c11 -Wall -Wno-unused-parameter
HOST_ELF := $(shell od -An -tx1 -j18 -N2 /bin/sh | tr -d ' \n')

SYSTEM = perfd/zrnperfd \
	passcoded/zrn-passcoded passcoded/zrn-passcode passcoded/pam_zrnpasscode.so \
	keyring/zrn-keyring \
	sensord/ztoscsf-sensord \
	modemd/ztoscorenetworkingd \
	coru/ztoscoru \
	splash/ztos-splash \
	pinpad/ztos-pinpad

system: $(SYSTEM)

check-arch-system: system
	@bad=0; for f in $(SYSTEM); do \
		[ "$$(od -An -tc -j1 -N3 $$f 2>/dev/null | tr -d ' ')" = ELF ] || continue; \
		m=$$(od -An -tx1 -j18 -N2 $$f | tr -d ' \n'); \
		if [ "$$m" != "$(HOST_ELF)" ]; then echo "$$f: built for another machine; run make clean"; bad=1; fi; \
	done; exit $$bad

install-system: check-arch-system
	install -Dm755 splash/ztos-splash /usr/local/bin/ztos-splash
	install -Dm755 pinpad/ztos-pinpad /usr/local/bin/ztos-pinpad
	install -Dm755 perfd/zrnperfd /usr/local/sbin/zrnperfd
	install -Dm644 perfd/zrnperfd.service /etc/systemd/system/zrnperfd.service
	install -Dm755 passcoded/zrn-passcoded /usr/local/sbin/zrn-passcoded
	install -Dm755 passcoded/zrn-passcode /usr/local/sbin/zrn-passcode
	install -Dm644 passcoded/zrn-passcoded.service /etc/systemd/system/zrn-passcoded.service
	install -Dm644 passcoded/README.md /usr/local/share/doc/bigos/zrn-passcode.md
	install -Dm755 passcoded/pam_zrnpasscode.so /usr/lib/security/pam_zrnpasscode.so
	install -Dm755 keyring/zrn-keyring /usr/local/bin/zrn-keyring
	install -Dm644 keyring/org.gnome.keyring.SystemPrompter.service /usr/local/share/dbus-1/services/org.gnome.keyring.SystemPrompter.service
	install -Dm644 keyring/org.gnome.keyring.PrivatePrompter.service /usr/local/share/dbus-1/services/org.gnome.keyring.PrivatePrompter.service
	install -Dm755 sensord/ztoscsf-sensord /usr/local/sbin/ztoscsf-sensord
	install -Dm644 sensord/ztoscsf-sensord.service /etc/systemd/system/ztoscsf-sensord.service
	install -Dm755 modemd/ztoscorenetworkingd /usr/local/sbin/ztoscorenetworkingd
	install -Dm644 modemd/ztoscorenetworking-modem.service /etc/systemd/system/ztoscorenetworking-modem.service
	install -Dm644 modemd/ztoscorenetworking.service /etc/systemd/system/ztoscorenetworking.service
	install -Dm755 coru/ztoscoru /usr/local/sbin/ztoscoru
	install -Dm644 coru/components /etc/ztoscoru/components
	install -Dm644 coru/ztoscoru.service /etc/systemd/system/ztoscoru.service

perfd/zrnperfd: perfd/zrnperfd.c perfd/tickle.c perfd/tickle.h background-apps.h ztos-user.h perfd/iblog.c perfd/iblog.h perfd/ibnet.c perfd/ibnet.h perfd/perfial.c perfd/perfial.h
	$(CC) $(CFLAGS) $(WARN) -o $@ perfd/zrnperfd.c perfd/tickle.c perfd/iblog.c perfd/ibnet.c perfd/perfial.c -lm

passcoded/zrn-passcoded: passcoded/zrn-passcoded.c passcoded/passcode-proto.h ztos-user.h
	$(CC) $(CFLAGS) $(WARN) -o $@ passcoded/zrn-passcoded.c -lcryptsetup -lcrypto -lpthread

passcoded/zrn-passcode: passcoded/zrn-passcode.c passcoded/passcode-proto.h
	$(CC) $(CFLAGS) $(WARN) -o $@ passcoded/zrn-passcode.c

passcoded/pam_zrnpasscode.so: passcoded/pam_zrnpasscode.c passcoded/passcode-proto.h
	$(CC) $(CFLAGS) $(WARN) -shared -fPIC -o $@ passcoded/pam_zrnpasscode.c -lpam

keyring/zrn-keyring: keyring/zrn-keyring.c
	$(CC) $(CFLAGS) $(WARN) -o $@ keyring/zrn-keyring.c $$(pkg-config --cflags --libs libsystemd)

sensord/ztoscsf-sensord: sensord/ztoscsf-sensord.c
	$(CC) $(CFLAGS) $(WARN) -o $@ sensord/ztoscsf-sensord.c -lm

modemd/ztoscorenetworkingd: modemd/ztoscorenetworkingd.c
	$(CC) $(CFLAGS) $(WARN) -o $@ modemd/ztoscorenetworkingd.c

coru/ztoscoru: coru/ztoscoru.c
	$(CC) $(CFLAGS) $(WARN) -o $@ coru/ztoscoru.c

splash/ztos-splash: splash/ztos-splash.c
	$(CC) $(CFLAGS) $(WARN) $(shell pkg-config --cflags cairo pangocairo libsystemd) -o $@ splash/ztos-splash.c \
		$(shell pkg-config --libs cairo pangocairo libsystemd) -lm

pinpad/ztos-pinpad: pinpad/ztos-pinpad.c
	$(CC) $(CFLAGS) $(WARN) -o $@ pinpad/ztos-pinpad.c

clean:
	rm -f perfd/zrnperfd passcoded/zrn-passcoded passcoded/zrn-passcode passcoded/pam_zrnpasscode.so \
		keyring/zrn-keyring sensord/ztoscsf-sensord modemd/ztoscorenetworkingd coru/ztoscoru \
		splash/ztos-splash pinpad/ztos-pinpad

.PHONY: all system check-arch-system install-system clean
