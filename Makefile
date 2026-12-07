NAME     := desktopmiracast
VERSION  := $(shell sed -n 's/^__version__ = "\(.*\)"/\1/p' desktopmiracast.py)
PREFIX   ?= /usr/local
DESTDIR  ?=
MAINTAINER ?= Filip Richter <richter.filip@gmail.com>

APPDIR   = $(PREFIX)/share/$(NAME)
BINDIR   = $(PREFIX)/bin
DESKDIR  = $(PREFIX)/share/applications
ICONDIR  = $(PREFIX)/share/icons/hicolor/scalable/apps

DEB_DEPENDS = python3 (>= 3.9), python3-gi, python3-numpy, \
	gir1.2-gtk-3.0, gir1.2-gdkpixbuf-2.0, gir1.2-nm-1.0, gir1.2-wnck-3.0, \
	gir1.2-gstreamer-1.0, gir1.2-gst-plugins-base-1.0, \
	gstreamer1.0-plugins-base, gstreamer1.0-plugins-good, \
	gstreamer1.0-plugins-bad, gstreamer1.0-plugins-ugly, \
	network-manager (>= 1.16), wpasupplicant, x11-xserver-utils, \
	pulseaudio-utils, libx11-6, libxext6, libxrender1, libxfixes3
DEB_RECOMMENDS = gstreamer1.0-libav, gstreamer1.0-vaapi

.PHONY: all install uninstall deb clean check

all:
	@echo "Použití: make install | make uninstall | make deb   (PREFIX=$(PREFIX))"

check:
	python3 -m py_compile desktopmiracast.py xcapture.py
	desktop-file-validate desktopmiracast.desktop || true

install:
	install -Dm644 desktopmiracast.py $(DESTDIR)$(APPDIR)/desktopmiracast.py
	install -Dm644 xcapture.py        $(DESTDIR)$(APPDIR)/xcapture.py
	install -d $(DESTDIR)$(BINDIR)
	sed 's#@APPDIR@#$(APPDIR)#' packaging/desktopmiracast.sh > $(DESTDIR)$(BINDIR)/$(NAME)
	chmod 755 $(DESTDIR)$(BINDIR)/$(NAME)
	install -Dm644 desktopmiracast.desktop $(DESTDIR)$(DESKDIR)/$(NAME).desktop
	install -Dm644 desktopmiracast.svg     $(DESTDIR)$(ICONDIR)/$(NAME).svg
	@if [ -z "$(DESTDIR)" ]; then \
		gtk-update-icon-cache -q -t $(PREFIX)/share/icons/hicolor 2>/dev/null || true; \
		update-desktop-database -q $(DESKDIR) 2>/dev/null || true; \
	fi

uninstall:
	rm -rf $(DESTDIR)$(APPDIR)
	rm -f  $(DESTDIR)$(BINDIR)/$(NAME) \
	       $(DESTDIR)$(DESKDIR)/$(NAME).desktop \
	       $(DESTDIR)$(ICONDIR)/$(NAME).svg

deb: check
	rm -rf build/deb
	$(MAKE) --no-print-directory install DESTDIR=$(CURDIR)/build/deb PREFIX=/usr
	install -d build/deb/DEBIAN build/deb/usr/share/doc/$(NAME)
	install -m644 README.md LICENSE build/deb/usr/share/doc/$(NAME)/
	printf '%s\n' \
		"Package: $(NAME)" \
		"Version: $(VERSION)" \
		"Section: video" \
		"Priority: optional" \
		"Architecture: all" \
		"Depends: $(DEB_DEPENDS)" \
		"Recommends: $(DEB_RECOMMENDS)" \
		"Installed-Size: $$(du -sk build/deb/usr | cut -f1)" \
		"Maintainer: $(MAINTAINER)" \
		"Description: Miracast (Wi-Fi Display) transmitter for the Linux X11 desktop" \
		" Mirrors the screen, a monitor or a single window to a TV over Miracast." \
		" Wi-Fi Direct is handled by NetworkManager; the RTSP/WFD session and the" \
		" H.264 + AAC stream are produced by the app with GStreamer." \
		> build/deb/DEBIAN/control
	mkdir -p dist
	dpkg-deb --root-owner-group --build build/deb dist/$(NAME)_$(VERSION)_all.deb
	@echo "Hotovo: dist/$(NAME)_$(VERSION)_all.deb"

clean:
	rm -rf build dist __pycache__
