# DesktopMiraCast

Jednoduchý **Miracast (Wi-Fi Display) vysílač pro Linux**. Zrcadlí obrazovku,
jeden monitor nebo jen vybrané okno na televizi nebo projektor, který umí
„Zrcadlení obrazovky“ / „Screen Mirroring“ – bez kabelu, bez Chromecastu
a bez společné Wi-Fi sítě.

- Wi-Fi Direct spojení s TV obstará **NetworkManager**.
- RTSP vyjednávání (WFD M1–M7) a stream **H.264 + AAC v MPEG-TS přes RTP**
  dělá aplikace sama pomocí **GStreamer**u.
- Obrazovka se snímá přes XRender + MIT-SHM: zmenšení na výstupní rozlišení
  udělá grafická karta, takže ani 4K monitor nezatěžuje X server.

## Co umí

- **Zdroj obrazu:** celý monitor (při více monitorech lze vybrat který) nebo
  jedno konkrétní okno (i když je překryté jiným oknem).
- **Na TV:** živá obrazovka, černá, nebo statický obrázek (dá se přepnout za
  běhu, třeba když potřebujete na chvíli něco skrýt).
- **Kvalita:** 480p / 720p / 1080p, volitelně 60 fps; experimentálně 4K, pokud
  ho TV nabízí. Aplikace vybere nejlepší režim, který TV podporuje.
- **Zvuk:** buď jen z televize (reproduktory počítače mlčí), nebo jen
  z počítače. Přepíná se za běhu.
- **Hardwarové kódování** přes VA-API (Intel/AMD), jinak softwarový x264.
- Nastavení se pamatuje v `~/.config/desktopmiracast.json`.

## Požadavky

| | |
|---|---|
| Systém | Linux s **X11** (Wayland zatím není podporován) |
| Wi-Fi | karta a ovladač s podporou **Wi-Fi Direct (P2P)** – ověříte příkazem `nmcli device`, musí se objevit zařízení typu `wifi-p2p` |
| NetworkManager | 1.16 nebo novější, s `wpa_supplicant` |
| Zvuk | PulseAudio nebo PipeWire (`pipewire-pulse`), nástroj `pactl` |
| TV | Miracast / „Zrcadlení obrazovky“ (Samsung, LG, Sony, Android TV, Fire TV, Miracast dongly…) |

Testováno na Linux Mint 21.3 (Ubuntu 22.04).

### Jméno počítače na TV

Aby televize zobrazila, kdo se připojuje (jako u telefonu), nastaví aplikace
jméno Wi-Fi Direct zařízení ve `wpa_supplicant`u – NetworkManager to sám
nedělá. K tomu musí být uživatel ve skupině **netdev**:

```bash
sudo usermod -aG netdev $USER
```

Pak restartujte počítač (stačí i `sudo systemctl reload dbus` a nové přihlášení). Použije se „pěkné“ jméno počítače
(`hostnamectl set-hostname --pretty "Notebook Filip"`), jinak hostname. Vlastní
jméno lze nastavit klíčem `"device_name"` v `~/.config/desktopmiracast.json`.
Bez skupiny netdev aplikace funguje dál, jen TV jméno nezobrazí.

## Instalace

### Balíček .deb (Ubuntu, Linux Mint, Debian, Pop!_OS…)

Stáhněte `desktopmiracast_<verze>_all.deb` ze stránky Releases a nainstalujte:

```bash
sudo apt install ./desktopmiracast_1.0.0_all.deb
```

`apt` doinstaluje všechny závislosti. Aplikace se pak objeví v menu jako
**DesktopMiraCast** (kategorie Zvuk a video), případně ji spustíte příkazem
`desktopmiracast`.

### Ze zdrojových kódů

Závislosti (Debian/Ubuntu):

```bash
sudo apt install python3-gi python3-numpy gir1.2-gtk-3.0 gir1.2-nm-1.0 gir1.2-wnck-3.0 gir1.2-gstreamer-1.0 gir1.2-gst-plugins-base-1.0 gstreamer1.0-plugins-base gstreamer1.0-plugins-good gstreamer1.0-plugins-bad gstreamer1.0-plugins-ugly gstreamer1.0-libav gstreamer1.0-vaapi x11-xserver-utils pulseaudio-utils
```

Spuštění bez instalace:

```bash
python3 desktopmiracast.py
```

Instalace do systému (výchozí `PREFIX=/usr/local`):

```bash
sudo make install
```

Odinstalace:

```bash
sudo make uninstall
```

Pro instalaci jen pro aktuálního uživatele použijte `make install PREFIX=~/.local`.

### Fedora / Arch

Balíček zatím není, aplikace ale běží ze zdrojových kódů. Potřebné balíčky
(názvy se mohou lišit): `python3-gobject`, `python3-numpy`, `gtk3`,
`NetworkManager-libnm`, `libwnck3`, `gstreamer1-plugins-{base,good,bad-free,ugly}`,
`gstreamer1-libav`, `xrandr`, `pulseaudio-utils`. Na Archu: `python-gobject`,
`python-numpy`, `libnm`, `libwnck3`, `gst-plugins-{base,good,bad,ugly}`, `gst-libav`,
`xorg-xrandr`, `libpulse`.

## Použití

1. Na televizi zapněte **Zrcadlení obrazovky** (Screen Mirroring / Miracast).
2. Spusťte DesktopMiraCast – sám začne hledat zařízení v okolí.
3. Vyberte TV v seznamu a klikněte na **Připojit**. Televize se může zeptat,
   zda spojení povolit.
4. Za pár sekund se obraz objeví na TV. Zdroj, obsah na TV i zvuk lze měnit
   za běhu; kvalita a 60 fps se projeví při dalším připojení.
5. **Odpojit** ukončí přenos a vrátí zvuk do reproduktorů počítače.

## Řešení problémů

**„Wi-Fi karta nepodporuje Wi-Fi Direct“** – NetworkManager nevidí P2P
zařízení. Zkontrolujte `nmcli device` a `iw list | grep -A10 "interface modes"`
(musí obsahovat `P2P-client` / `P2P-GO`). Některé ovladače (hlavně USB
adaptéry) P2P nepodporují.

**TV se připojí přes Wi-Fi Direct, ale obraz nepřijde** – televize se k
počítači připojuje na TCP port **7236**. Pokud máte zapnutý firewall, povolte ho:

```bash
sudo ufw allow 7236/tcp
```

**Obraz se seká nebo rozpadá** – snižte kvalitu na 720p, vypněte 60 fps,
přibližte počítač k TV. Wi-Fi Direct sdílí rádio s běžnou Wi-Fi; pokud jste
připojení k síti na jiném kanálu, propustnost klesá.

**Problémy s hardwarovým kódováním** – vypněte volbu
„Hardwarové kódování (VA-API)“, použije se softwarový x264.

**Po pádu aplikace nehraje zvuk** – aplikace při dalším spuštění sama uklidí
virtuální výstup `DesktopMiraCast-TV`. Ručně: v nastavení zvuku vyberte zpět
své reproduktory.

**TV u připojení nezobrazuje jméno počítače** – viz
[Jméno počítače na TV](#jméno-počítače-na-tv). Některé televize si jméno
pamatují z dřívějšího spárování; pomůže smazat zařízení v seznamu na TV.

Ladicí výpis (RTSP komunikace, zvolený režim, GStreamer pipeline) se vypisuje
na standardní výstup – spusťte `desktopmiracast` z terminálu.

## Sestavení balíčku

```bash
make deb
```

Vytvoří `dist/desktopmiracast_<verze>_all.deb`. Verze se bere z proměnné
`__version__` v `desktopmiracast.py`, správce je nastavený v `Makefile` (lze přepsat
`make deb MAINTAINER="Jméno <email>"`).

## Vydání nové verze

GitHub Action ([`.github/workflows/build.yml`](.github/workflows/build.yml))
sestaví `.deb` při každém push a pull requestu a nabídne ho ke stažení
v záložce Actions. Release se vytvoří po pushnutí tagu:

1. Zvyšte `__version__` v `desktopmiracast.py` a commitněte.
2. `git tag v1.0.1 && git push origin main v1.0.1`

Workflow zkontroluje, že tag odpovídá `__version__`, a k vydání přiloží
`desktopmiracast_<verze>_all.deb`.

## Licence

[MIT](LICENSE)
