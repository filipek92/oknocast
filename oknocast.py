#!/usr/bin/env python3
"""OknoCast – jednoduchý Miracast (Wi-Fi Display) vysílač pro Linux / X11.

Wi-Fi Direct spojení řeší NetworkManager, RTSP vyjednávání (WFD M1–M7)
a stream (H.264 + AAC v MPEG-TS přes RTP) dělá tahle aplikace s GStreamerem.
"""
import json
import os
import re
import socket
import subprocess
import threading
import time
import uuid

__version__ = "1.0.0"

import gi
gi.require_version("Gtk", "3.0")
gi.require_version("NM", "1.0")
gi.require_version("Gst", "1.0")
gi.require_version("GstVideo", "1.0")
gi.require_version("GdkPixbuf", "2.0")
gi.require_version("Wnck", "3.0")
import numpy as np  # noqa: E402
from gi.repository import GdkPixbuf, Gio, GLib, Gst, GstVideo, Gtk, NM, Wnck  # noqa: E402

from xcapture import ScreenGrabber  # noqa: E402

RTSP_PORT = 7236
CONFIG_PATH = os.path.expanduser("~/.config/oknocast.json")
OLD_CONFIG_PATH = os.path.expanduser("~/.config/desktopmiracast.json")  # dřívější název DesktopMiraCast
# WFD IE: subelement 0 (Device Information), délka 6:
#   device info 0x0010 = WFD source, session available; control port 7236; max 50 Mbit/s
WFD_IES = bytes.fromhex("000006" "0010" "1c44" "0032")

# CEA bit -> (šířka, výška, fps, H.264 level bit)
# CEA bit -> (šířka, výška, fps, H.264 level bit); seřazeno od nejlepšího.
# Bity 17/18 (4K) jsou z rozšířené tabulky Wi-Fi Display R2 / MS-WFDPE,
# level bity: 0=3.1 1=3.2 2=4 3=4.1 4=4.2 5=5 6=5.1 7=5.2
CEA_MODES = [
    (18, 3840, 2160, 60, 0x80),  # 4K60, level 5.2
    (17, 3840, 2160, 30, 0x40),  # 4K30, level 5.1
    (8, 1920, 1080, 60, 0x10),   # 1080p60, level 4.2
    (7, 1920, 1080, 30, 0x04),   # 1080p30, level 4
    (6, 1280, 720, 60, 0x02),    # 720p60, level 3.2
    (5, 1280, 720, 30, 0x01),    # 720p30, level 3.1
    (0, 640, 480, 60, 0x01),     # 640x480p60 (povinný)
]
CEA_NAMES = {0: "480p60", 1: "480p60", 3: "576p50", 5: "720p30", 6: "720p60",
             7: "1080p30", 8: "1080p60", 10: "720p25", 11: "720p50", 12: "1080p25",
             13: "1080p50", 15: "720p24", 16: "1080p24", 17: "4K30", 18: "4K60",
             19: "4096×2160p30", 20: "4096×2160p60", 21: "4K25", 22: "4K50", 25: "4K24"}
# kbit/s podle rozlišení a fps
BITRATES = {(2160, 60): 30000, (2160, 30): 20000, (1080, 60): 12000, (1080, 30): 8000,
            (720, 60): 6000, (720, 30): 5000, (480, 60): 2000}


def log(*a):
    print(time.strftime("%H:%M:%S"), *a, flush=True)


def list_monitors():
    out = subprocess.run(["xrandr", "--query"], capture_output=True, text=True).stdout
    mons = []
    for m in re.finditer(r"^(\S+) connected (primary )?(\d+)x(\d+)\+(\d+)\+(\d+)", out, re.M):
        name, prim, w, h, x, y = m.groups()
        mons.append({"name": name, "primary": bool(prim), "w": int(w), "h": int(h),
                     "x": int(x), "y": int(y)})
    mons.sort(key=lambda m: not m["primary"])
    return mons


def static_frame(content, w, h):
    """Snímek BGRx w×h: černý, nebo obrázek vložený se zachováním poměru stran."""
    if content[0] == "image":
        try:
            pb = GdkPixbuf.Pixbuf.new_from_file(content[1])
            scale = min(w / pb.get_width(), h / pb.get_height())
            sw, sh = max(1, round(pb.get_width() * scale)), max(1, round(pb.get_height() * scale))
            canvas = GdkPixbuf.Pixbuf.new(GdkPixbuf.Colorspace.RGB, False, 8, w, h)
            canvas.fill(0x000000ff)
            ox, oy = (w - sw) // 2, (h - sh) // 2
            pb.composite(canvas, ox, oy, sw, sh, ox, oy, scale, scale,
                         GdkPixbuf.InterpType.HYPER, 255)
            rs = canvas.get_rowstride()
            rgb = np.frombuffer(canvas.get_pixels(), np.uint8)
            rgb = np.lib.stride_tricks.as_strided(rgb, (h, w, 3), (rs, 3, 1))
            out = np.zeros((h, w, 4), np.uint8)
            out[..., 0], out[..., 1], out[..., 2] = rgb[..., 2], rgb[..., 1], rgb[..., 0]
            return out.tobytes()
        except Exception as e:  # noqa: BLE001
            log("Nelze načíst obrázek:", e)
    return bytes(w * h * 4)


def load_config():
    if not os.path.exists(CONFIG_PATH) and os.path.exists(OLD_CONFIG_PATH):
        try:
            os.rename(OLD_CONFIG_PATH, CONFIG_PATH)
        except OSError:
            pass
    try:
        with open(CONFIG_PATH) as f:
            return json.load(f)
    except (OSError, ValueError):
        return {}


def save_config(cfg):
    os.makedirs(os.path.dirname(CONFIG_PATH), exist_ok=True)
    with open(CONFIG_PATH, "w") as f:
        json.dump(cfg, f, indent=2)


TV_SINK = "oknocast_tv"
OLD_TV_SINKS = ("desktopmiracast_tv",)  # z dřívějších verzí, uklízí se po pádu


def pactl(*args):
    try:
        return subprocess.run(["pactl", *args], capture_output=True, text=True,
                              timeout=5).stdout.strip()
    except Exception as e:  # noqa: BLE001
        log("pactl selhal:", e)
        return ""


class AudioRouter:
    """Zvuk 'tv': virtuální výstup, jehož záznam jde do TV, a reproduktory mlčí.
    Zvuk 'local': vše hraje z počítače, do TV jde ticho."""

    def __init__(self, cfg):
        self.cfg = cfg
        self.module = None
        self.want_tv = cfg.get("audio_tv", True)
        self.on_tv = False  # skutečný stav
        self.cleanup_leftover()

    def cleanup_leftover(self):
        """Po pádu aplikace mohl zůstat virtuální výstup nastavený jako výchozí."""
        for line in pactl("list", "short", "modules").splitlines():
            if any(name in line for name in (TV_SINK, *OLD_TV_SINKS)):
                orig = self.cfg.get("orig_sink")
                if orig:
                    self._move_all(orig)
                pactl("unload-module", line.split()[0])

    def _move_all(self, sink):
        pactl("set-default-sink", sink)
        for line in pactl("list", "short", "sink-inputs").splitlines():
            pactl("move-sink-input", line.split()[0], sink)

    def ensure_sink(self):
        """Vytvoří virtuální výstup pro TV; vrací zařízení pro záznam (pulsesrc)."""
        if self.module is None:
            self.module = pactl("load-module", "module-null-sink", f"sink_name={TV_SINK}",
                                "sink_properties=device.description=OknoCast-TV") or None
        return TV_SINK + ".monitor"

    def set_remote(self, tv):
        self.want_tv = tv
        self.apply()

    def apply(self):
        if self.module is None or self.want_tv == self.on_tv:
            return
        if self.want_tv:
            cur = pactl("get-default-sink")
            if cur and cur != TV_SINK:
                self.cfg["orig_sink"] = cur
                save_config(self.cfg)
            self._move_all(TV_SINK)
        else:
            self._move_all(self.cfg.get("orig_sink") or "@DEFAULT_SINK@")
        self.on_tv = self.want_tv
        log("Zvuk:", "TV" if self.on_tv else "počítač")

    def cleanup(self):
        if self.module is None:
            return
        if self.on_tv:
            self._move_all(self.cfg.get("orig_sink") or "@DEFAULT_SINK@")
            self.on_tv = False
        pactl("unload-module", self.module)
        self.module = None


WPAS = "fi.w1.wpa_supplicant1"


def device_name(cfg):
    """Jméno, pod kterým nás uvidí TV: z nastavení, jinak „pěkné“ jméno počítače."""
    name = cfg.get("device_name")
    if not name:
        try:
            with open("/etc/machine-info") as f:
                m = re.search(r'^PRETTY_HOSTNAME="?(.*?)"?$', f.read(), re.M)
                name = m.group(1) if m else ""
        except OSError:
            pass
    name = name or socket.gethostname() or "OknoCast"
    return name.encode()[:32].decode(errors="ignore")  # WPS: max 32 bajtů


def set_p2p_device_name(ifnames, name):
    """Nastaví jméno Wi-Fi Direct zařízení ve wpa_supplicantu (NetworkManager to nedělá,
    takže TV jinak zobrazí prázdné jméno). Vrací None, nebo text chyby."""
    try:
        bus = Gio.bus_get_sync(Gio.BusType.SYSTEM, None)
    except GLib.Error as e:
        return e.message
    err = "wpa_supplicant nezná P2P rozhraní"
    for ifname in ifnames:
        try:
            path = bus.call_sync(WPAS, "/fi/w1/wpa_supplicant1", WPAS, "GetInterface",
                                 GLib.Variant("(s)", (ifname,)), GLib.VariantType("(o)"),
                                 Gio.DBusCallFlags.NONE, 3000, None).unpack()[0]
            cfg = GLib.Variant("a{sv}", {"DeviceName": GLib.Variant("s", name)})
            bus.call_sync(WPAS, path, "org.freedesktop.DBus.Properties", "Set",
                          GLib.Variant("(ssv)", (WPAS + ".Interface.P2PDevice",
                                                 "P2PDeviceConfig", cfg)),
                          None, Gio.DBusCallFlags.NONE, 3000, None)
            log(f"Jméno Wi-Fi Direct zařízení ({ifname}): {name}")
            err = None
        except GLib.Error as e:
            remote = Gio.DBusError.get_remote_error(e) or ""
            if "AccessDenied" in remote:
                return "přístup k wpa_supplicantu odepřen"
            if "InterfaceUnknown" not in remote:
                log(f"Nastavení jména na {ifname} selhalo:", e.message)
    return err


def have(element):
    return Gst.ElementFactory.find(element) is not None


# --------------------------------------------------------------------------- RTSP / WFD
class WfdSession:
    """Jedno RTSP spojení s TV (sink). Běží ve vlastním vlákně."""

    def __init__(self, sock, opts, status_cb, ended_cb):
        self.sock = sock
        self.opts = opts
        self.status = status_cb
        self.ended = ended_cb
        self.cseq = 0
        self.buf = b""
        self.sink_ip = sock.getpeername()[0]
        self.my_ip = sock.getsockname()[0]
        self.rtp_port = 1028
        self.mode = CEA_MODES[-1]
        self.audio = False
        self.pipeline = None
        self.session_id = str(int(time.time()) % 100000000)
        self.alive = True
        self.lock = threading.Lock()

    # --- I/O
    def send(self, text):
        log(">>>", text.replace("\r\n", " | ")[:300])
        with self.lock:
            self.sock.sendall(text.encode())

    def request(self, method, url, body="", extra=""):
        self.cseq += 1
        msg = f"{method} {url} RTSP/1.0\r\nCSeq: {self.cseq}\r\n{extra}"
        if body:
            msg += f"Content-Type: text/parameters\r\nContent-Length: {len(body)}\r\n"
        self.send(msg + "\r\n" + body)

    def reply(self, cseq, extra=""):
        self.send(f"RTSP/1.0 200 OK\r\nCSeq: {cseq}\r\n{extra}\r\n")

    def read_msg(self):
        while True:
            if b"\r\n\r\n" in self.buf:
                head, rest = self.buf.split(b"\r\n\r\n", 1)
                lines = head.decode(errors="replace").split("\r\n")
                hdr = {}
                for ln in lines[1:]:
                    if ":" in ln:
                        k, v = ln.split(":", 1)
                        hdr[k.strip().lower()] = v.strip()
                n = int(hdr.get("content-length", "0"))
                if len(rest) >= n:
                    body, self.buf = rest[:n].decode(errors="replace"), rest[n:]
                    log("<<<", (" | ".join(lines) + " || " + body.replace("\r\n", " | "))[:400])
                    return lines[0], hdr, body
            data = self.sock.recv(4096)
            if not data:
                raise ConnectionError("TV ukončila spojení")
            self.buf += data

    def wait_reply(self):
        """Čte zprávy, dokud nepřijde odpověď; mezitím obsluhuje požadavky TV."""
        while True:
            first, hdr, body = self.read_msg()
            if first.startswith("RTSP/"):
                if " 200 " not in first + " ":
                    raise RuntimeError("TV odpověděla: " + first)
                return hdr, body
            self.handle_request(first, hdr, body)

    def handle_request(self, first, hdr, body):
        method = first.split(" ")[0]
        cseq = hdr.get("cseq", "0")
        if method == "OPTIONS":
            self.reply(cseq, "Public: org.wfa.wfd1.0, SET_PARAMETER, GET_PARAMETER, "
                             "SETUP, PLAY, PAUSE, TEARDOWN\r\n")
        elif method == "SETUP":
            m = re.search(r"client_port=(\d+)", hdr.get("transport", ""))
            if m:
                self.rtp_port = int(m.group(1))
            self.reply(cseq, f"Session: {self.session_id};timeout=30\r\n"
                             f"Transport: RTP/AVP/UDP;unicast;client_port={self.rtp_port};"
                             f"server_port=5004\r\n")
        elif method == "PLAY":
            self.reply(cseq, f"Session: {self.session_id}\r\nRange: npt=now-\r\n")
            GLib.idle_add(self.start_stream)
        elif method == "PAUSE":
            self.reply(cseq, f"Session: {self.session_id}\r\n")
        elif method == "TEARDOWN":
            self.reply(cseq, f"Session: {self.session_id}\r\n")
            raise ConnectionError("TV ukončila přenos (TEARDOWN)")
        elif method == "SET_PARAMETER" and "wfd_idr_request" in body:
            self.reply(cseq)
            GLib.idle_add(self.force_keyframe)
        else:
            self.reply(cseq)

    # --- WFD vyjednávání
    def run(self):
        try:
            self.negotiate()
            last_keepalive = time.time()
            self.sock.settimeout(1.0)
            while self.alive:
                try:
                    first, hdr, body = self.read_msg()
                    if not first.startswith("RTSP/"):
                        self.handle_request(first, hdr, body)
                except socket.timeout:
                    pass
                if time.time() - last_keepalive > 20:
                    self.request("GET_PARAMETER", "rtsp://localhost/wfd1.0",
                                 extra=f"Session: {self.session_id}\r\n")
                    last_keepalive = time.time()
        except Exception as e:  # noqa: BLE001
            log("Session end:", e)
            if self.alive:
                GLib.idle_add(self.status, f"Spojení s TV skončilo: {e}")
        finally:
            self.stop()
            GLib.idle_add(self.ended)

    def negotiate(self):
        GLib.idle_add(self.status, f"TV ({self.sink_ip}) se připojila, vyjednávám…")
        # M1
        self.request("OPTIONS", "*", extra="Require: org.wfa.wfd1.0\r\n")
        self.wait_reply()
        # M2 (TV pošle OPTIONS) se obslouží v wait_reply u M3
        # M3
        self.request("GET_PARAMETER", "rtsp://localhost/wfd1.0",
                     "wfd_video_formats\r\nwfd_audio_codecs\r\nwfd_client_rtp_ports\r\n")
        _, body = self.wait_reply()
        params = {}
        for ln in body.split("\r\n"):
            if ":" in ln:
                k, v = ln.split(":", 1)
                params[k.strip()] = v.strip()

        m = re.search(r"unicast\s+(\d+)", params.get("wfd_client_rtp_ports", ""))
        if m:
            self.rtp_port = int(m.group(1))

        cea, cea_digits, sink_level = 1, 8, 0x01
        vf = params.get("wfd_video_formats", "").split(",")[0].split()
        if len(vf) >= 5:
            try:
                sink_level = int(vf[3], 16)
                cea, cea_digits = int(vf[4], 16), len(vf[4])
            except ValueError:
                pass
        offered = [CEA_NAMES.get(b, f"bit{b}") for b in range(32) if cea >> b & 1]
        offered = list(dict.fromkeys(offered))
        log("TV nabízí:", ", ".join(offered), f"(max H.264 level bit 0x{sink_level:02x})")
        best = next((n for b, n in sorted(CEA_NAMES.items(), reverse=True) if cea >> b & 1), "?")
        GLib.idle_add(self.status, f"TV umí nejvýš {best}, vyjednávám…")
        self.tv_offer = ", ".join(offered)

        max_h, allow60 = self.opts["max_height"], self.opts["fps60"]
        for mode in CEA_MODES:
            bit, w, h, fps, level = mode
            if not cea >> bit & 1 or h > max_h or (fps == 60 and not allow60 and h > 480):
                continue
            if level > sink_level and h > 1080:
                continue  # TV by 4K stream nedekódovala
            self.mode = mode
            break
        bit, w, h, fps, level = self.mode
        level = min(level, max(sink_level, 0x01))
        self.mode = (bit, w, h, fps, level)
        log(f"Režim: {w}x{h}@{fps}, RTP port {self.rtp_port}")
        cea_field = f"{1 << bit:0{max(cea_digits, 8 if bit < 32 else 10)}x}"
        self.audio = self.opts["audio"] and "AAC" in params.get("wfd_audio_codecs", "")
        audio_line = "wfd_audio_codecs: AAC 00000001 00\r\n" if self.audio else ""

        # M4
        body = (f"wfd_video_formats: 00 00 01 {level:02x} {cea_field} 00000000 00000000 "
                f"00 0000 0000 00 none none\r\n"
                f"{audio_line}"
                f"wfd_presentation_URL: rtsp://{self.my_ip}/wfd1.0/streamid=0 none\r\n"
                f"wfd_client_rtp_ports: RTP/AVP/UDP;unicast {self.rtp_port} 0 mode=play\r\n")
        self.request("SET_PARAMETER", "rtsp://localhost/wfd1.0", body)
        self.wait_reply()
        # M5 -> TV pošle SETUP (M6) a PLAY (M7)
        self.request("SET_PARAMETER", "rtsp://localhost/wfd1.0", "wfd_trigger_method: SETUP\r\n")
        self.wait_reply()

    # --- GStreamer
    def build_pipeline(self):
        _, w, h, fps, _ = self.mode
        kbps = BITRATES.get((h, fps), 8000)
        src = (f"appsrc name=src is-live=true do-timestamp=true format=time block=false "
               f"max-bytes={w * h * 8} caps=video/x-raw,format=BGRx,width={w},height={h},"
               f"framerate={fps}/1,pixel-aspect-ratio=1/1 ! "
               f"queue leaky=downstream max-size-buffers=2 ! ")
        if self.opts["hw"] and have("vaapih264enc"):
            # vaapipostproc u BGRx prohazuje R a B (gstreamer-vaapi 1.20 + iHD), proto převod na CPU
            video = (src + "videoconvert n-threads=2 ! video/x-raw,format=NV12 ! "
                     f"vaapih264enc name=enc rate-control=cbr bitrate={kbps} "
                     f"keyframe-period={fps} ! video/x-h264,profile=constrained-baseline ! ")
        else:
            video = (src + "videoconvert n-threads=4 ! video/x-raw,format=I420 ! "
                     f"x264enc name=enc tune=zerolatency speed-preset=ultrafast "
                     f"bitrate={kbps} key-int-max={fps} bframes=0 ! "
                     f"video/x-h264,profile=constrained-baseline ! ")
        video += "h264parse config-interval=-1 ! queue ! mux.sink_4113 "
        pipe = video
        mon_dev = self.opts["audio_router"].ensure_sink() if self.audio else None
        if mon_dev:
            aac = "avenc_aac" if have("avenc_aac") else "voaacenc"
            pipe += (f"pulsesrc device={mon_dev} do-timestamp=true ! "
                     f"audio/x-raw,rate=48000,channels=2 ! audioconvert ! audioresample ! "
                     f"audio/x-raw,rate=48000,channels=2 ! {aac} bitrate=128000 ! aacparse ! "
                     f"queue ! mux.sink_4352 ")
        pipe += (f"mpegtsmux name=mux alignment=7 ! rtpmp2tpay ! "
                 f"udpsink host={self.sink_ip} port={self.rtp_port} sync=false async=false")
        return pipe

    def start_stream(self):
        if self.pipeline or not self.alive:
            return False
        desc = self.build_pipeline()
        log("Pipeline:", desc)
        try:
            self.pipeline = Gst.parse_launch(desc)
        except GLib.Error as e:
            self.status(f"Chyba GStreameru: {e.message}")
            return False
        bus = self.pipeline.get_bus()
        bus.add_signal_watch()
        bus.connect("message::error", self.on_error)
        if self.audio:
            self.opts["audio_router"].apply()  # výstup už existuje -> přesměrovat zvuk
        self.pipeline.set_state(Gst.State.PLAYING)
        threading.Thread(target=self.capture_loop, args=(self.pipeline,), daemon=True).start()
        _, w, h, fps, _ = self.mode
        self.status(f"Vysílám na TV: {w}×{h} @ {fps} fps" + (" + zvuk" if self.audio else ""))
        return False

    def on_error(self, _bus, msg):
        err, dbg = msg.parse_error()
        log("GStreamer error:", err.message, dbg)
        self.status(f"Chyba přenosu: {err.message}")

    def force_keyframe(self):
        enc = self.pipeline.get_by_name("enc") if self.pipeline else None
        if enc:
            enc.send_event(GstVideo.video_event_new_upstream_force_key_unit(
                Gst.CLOCK_TIME_NONE, True, 0))
        return False

    def capture_loop(self, pipeline):
        """Snímá obrazovku (GPU zmenšení přes XRender) a posílá snímky do appsrc."""
        _, w, h, fps, _ = self.mode
        appsrc = pipeline.get_by_name("src")
        mon = list_monitors()[0]
        try:
            grabber = ScreenGrabber(w, h, (mon["x"], mon["y"], mon["w"], mon["h"]))
        except Exception as e:  # noqa: BLE001
            GLib.idle_add(self.status, f"Snímání obrazovky selhalo: {e}")
            return
        source, gstatus = None, "ok"
        content, static = None, None
        period = 1.0 / fps
        nxt = time.monotonic()
        try:
            while self.alive and self.pipeline is pipeline:
                if self.opts["source"] != source:
                    source = self.opts["source"]
                    if source[0] == "win":
                        grabber.set_window(source[1])
                    else:
                        m = source[1]
                        grabber.set_region(m["x"], m["y"], m["w"], m["h"])
                if self.opts["content"] != content:
                    content = self.opts["content"]
                    static = None if content[0] == "screen" else static_frame(content, w, h)
                frame = static if static is not None else grabber.grab()
                if static is None and grabber.status != gstatus:
                    gstatus = grabber.status
                    msg = {"gone": "Sdílené okno bylo zavřeno – na TV je černá.",
                           "hidden": "Sdílené okno je minimalizované – na TV zůstává poslední obraz.",
                           "ok": "Vysílám na TV."}[gstatus]
                    GLib.idle_add(self.status, msg)
                appsrc.emit("push-buffer", Gst.Buffer.new_wrapped(frame))
                nxt += period
                delay = nxt - time.monotonic()
                if delay > 0:
                    time.sleep(delay)
                else:
                    nxt = time.monotonic()
        except Exception as e:  # noqa: BLE001
            log("Capture error:", repr(e))
            GLib.idle_add(self.status, f"Snímání obrazovky selhalo: {e}")
        finally:
            grabber.close()

    def set_source(self, source):
        self.opts["source"] = source

    def set_content(self, content):
        self.opts["content"] = content

    def stop(self):
        self.alive = False
        p, self.pipeline = self.pipeline, None
        if p:
            GLib.idle_add(lambda: (p.set_state(Gst.State.NULL), False)[1])
        try:
            self.sock.close()
        except OSError:
            pass

    def teardown(self):
        if self.alive:
            try:
                self.request("SET_PARAMETER", "rtsp://localhost/wfd1.0",
                             "wfd_trigger_method: TEARDOWN\r\n")
            except OSError:
                pass
        self.stop()


class RtspServer:
    def __init__(self, on_client):
        self.on_client = on_client
        self.srv = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        self.srv.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        self.srv.bind(("0.0.0.0", RTSP_PORT))
        self.srv.listen(1)
        threading.Thread(target=self.loop, daemon=True).start()

    def loop(self):
        while True:
            try:
                conn, addr = self.srv.accept()
            except OSError:
                return
            log("RTSP spojení od", addr)
            conn.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
            self.on_client(conn)

    def close(self):
        try:
            self.srv.shutdown(socket.SHUT_RDWR)
        except OSError:
            pass
        self.srv.close()


# --------------------------------------------------------------------------- GUI
class App(Gtk.Window):
    def __init__(self):
        super().__init__(title="OknoCast")
        self.set_default_size(460, 420)
        self.set_border_width(12)
        icon = os.path.join(os.path.dirname(os.path.abspath(__file__)), "oknocast.svg")
        if os.path.exists(icon):
            self.set_icon_from_file(icon)
        else:
            self.set_icon_name("oknocast")
        self.nm = NM.Client.new(None)
        self.p2p = next((d for d in self.nm.get_devices()
                         if isinstance(d, NM.DeviceWifiP2P)), None)
        self.active = None
        self.server = None
        self.session = None
        self.monitors = list_monitors()

        box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=8)
        self.add(box)

        hdr = Gtk.Box(spacing=6)
        lbl = Gtk.Label(xalign=0)
        lbl.set_markup("<b>Nalezená zařízení</b>")
        hdr.pack_start(lbl, True, True, 0)
        self.spinner = Gtk.Spinner()
        hdr.pack_start(self.spinner, False, False, 0)
        self.scan_btn = Gtk.Button(label="Hledat znovu")
        self.scan_btn.connect("clicked", lambda *_: self.start_scan())
        hdr.pack_start(self.scan_btn, False, False, 0)
        box.pack_start(hdr, False, False, 0)

        self.store = Gtk.ListStore(str, str, str, int)  # name, mac, popisek, signál
        self.view = Gtk.TreeView(model=self.store, headers_visible=False)
        self.view.append_column(Gtk.TreeViewColumn("Zařízení", Gtk.CellRendererText(), markup=2))
        self.view.connect("row-activated", lambda *_: self.on_connect())
        sw = Gtk.ScrolledWindow()
        sw.set_min_content_height(140)
        sw.add(self.view)
        box.pack_start(sw, True, True, 0)

        grid = Gtk.Grid(column_spacing=8, row_spacing=6)
        grid.attach(Gtk.Label(label="Zdroj:", xalign=0), 0, 0, 1, 1)
        self.mon_combo = Gtk.ComboBoxText(hexpand=True)
        self.mon_combo.set_wrap_width(0)
        self.fill_sources()
        self.mon_combo.set_active_id("mon:0")
        self.mon_combo.connect("changed", self.on_monitor_changed)
        self.mon_combo.connect("notify::popup-shown", self.on_sources_popup)
        grid.attach(self.mon_combo, 1, 0, 1, 1)

        grid.attach(Gtk.Label(label="Kvalita:", xalign=0), 0, 1, 1, 1)
        self.cfg = load_config()
        self.audio_router = AudioRouter(self.cfg)
        qbox = Gtk.Box(spacing=8)
        self.q_combo = Gtk.ComboBoxText(hexpand=True)
        for t in ("4K, pokud ji TV umí – experimentální (max ~15 fps)", "1080p", "720p", "480p – nouzově"):
            self.q_combo.append_text(t)
        self.q_combo.set_active(self.cfg.get("quality", 1))
        self.q_combo.connect("changed", self.on_quality_changed)
        qbox.pack_start(self.q_combo, True, True, 0)
        self.fps_chk = Gtk.CheckButton(label="60 fps")
        self.fps_chk.set_tooltip_text("Plynulejší pohyb, pokud ho TV podporuje. Víc zatěžuje počítač i Wi-Fi.")
        self.fps_chk.set_active(self.cfg.get("fps60", False))
        self.fps_chk.connect("toggled", self.on_quality_changed)
        qbox.pack_start(self.fps_chk, False, False, 0)
        grid.attach(qbox, 1, 1, 1, 1)
        self.q_combo.set_tooltip_text("Projeví se při příštím připojení.")

        grid.attach(Gtk.Label(label="Zvuk:", xalign=0), 0, 2, 1, 1)
        abox = Gtk.Box(spacing=0)
        abox.get_style_context().add_class("linked")
        self.audio_local = Gtk.RadioButton.new_with_label_from_widget(None, "Počítač")
        self.audio_tv = Gtk.RadioButton.new_with_label_from_widget(self.audio_local, "TV")
        for b in (self.audio_local, self.audio_tv):
            b.set_mode(False)
            abox.pack_start(b, True, True, 0)
        self.audio_tv.set_tooltip_text("Zvuk hraje jen z televize, reproduktory počítače mlčí.")
        self.audio_local.set_tooltip_text("Zvuk hraje z počítače, televize je potichu.")
        (self.audio_tv if self.cfg.get("audio_tv", True) else self.audio_local).set_active(True)
        self.audio_tv.connect("toggled", self.on_audio_toggled)
        grid.attach(abox, 1, 2, 1, 1)
        self.hw_chk = Gtk.CheckButton(label="Hardwarové kódování (VA-API)")
        self.hw_chk.set_active(have("vaapih264enc"))
        self.hw_chk.set_sensitive(have("vaapih264enc"))
        grid.attach(self.hw_chk, 1, 3, 1, 1)

        grid.attach(Gtk.Label(label="Na TV:", xalign=0), 0, 4, 1, 1)
        cbox = Gtk.Box(spacing=0)
        cbox.get_style_context().add_class("linked")
        self.content_btns = {}
        group = None
        for key, text in (("screen", "Obrazovka"), ("black", "Černá"), ("image", "Obrázek")):
            b = Gtk.RadioButton.new_with_label_from_widget(group, text)
            b.set_mode(False)  # vzhled tlačítka
            group = group or b
            b.connect("toggled", self.on_content_toggled, key)
            cbox.pack_start(b, True, True, 0)
            self.content_btns[key] = b
        grid.attach(cbox, 1, 4, 1, 1)

        self.img_chooser = Gtk.FileChooserButton(title="Vyberte obrázek pro TV")
        flt = Gtk.FileFilter()
        flt.set_name("Obrázky")
        flt.add_pixbuf_formats()
        self.img_chooser.add_filter(flt)
        if self.cfg.get("image") and os.path.exists(self.cfg["image"]):
            self.img_chooser.set_filename(self.cfg["image"])
        self.img_chooser.connect("file-set", self.on_image_set)
        grid.attach(self.img_chooser, 1, 5, 1, 1)
        box.pack_start(grid, False, False, 0)

        self.btn = Gtk.Button(label="Připojit")
        self.btn.get_style_context().add_class("suggested-action")
        self.btn.connect("clicked", lambda *_: self.on_connect())
        box.pack_start(self.btn, False, False, 0)

        self.status_lbl = Gtk.Label(xalign=0, wrap=True, selectable=True)
        box.pack_start(self.status_lbl, False, False, 0)

        self.connect("destroy", self.on_quit)
        self.show_all()

        if not self.p2p:
            self.set_status("Wi-Fi karta nepodporuje Wi-Fi Direct (NetworkManager nevidí P2P zařízení).")
            self.btn.set_sensitive(False)
            self.scan_btn.set_sensitive(False)
            return
        self.name_hint = ""
        # NM pojmenuje P2P zařízení „p2p-dev-<wifi>“, ve wpa_supplicantu je to ale <wifi>
        parent = self.p2p.get_iface().removeprefix("p2p-dev-")
        err = set_p2p_device_name([parent, self.p2p.get_iface()], device_name(self.cfg))
        if err:
            log("Jméno pro TV nenastaveno:", err)
            self.name_hint = (" TV neuvidí jméno počítače – přidejte se do skupiny netdev "
                              "(viz README).")
        self.p2p.connect("notify::peers", lambda *_: self.refresh_peers())
        self.start_scan()
        GLib.timeout_add_seconds(25, self.rescan_tick)

    # --- stav
    def set_status(self, text):
        log("STATUS:", text)
        self.status_lbl.set_text(text)
        return False

    # --- hledání
    def start_scan(self):
        if self.active:
            return
        self.spinner.start()
        self.set_status("Hledám bezdrátové obrazovky… (na TV zapněte „Zrcadlení obrazovky“)"
                        + self.name_hint)

        def done(dev, res):
            try:
                dev.start_find_finish(res)
            except GLib.Error as e:
                self.set_status(f"Hledání selhalo: {e.message}")
                self.spinner.stop()
        self.p2p.start_find(None, None, done)
        GLib.timeout_add_seconds(20, lambda: (self.spinner.stop(), False)[1])

    def rescan_tick(self):
        if not self.active:
            self.start_scan()
        return True

    def refresh_peers(self):
        sel = self.selected_mac()
        self.store.clear()
        for p in self.p2p.get_peers():
            ies = p.get_wfd_ies()
            ies = ies.get_data() if ies else b""
            # Device info bity 1:0 = typ; 1 = primary sink, 3 = dual role. 0 = source (přeskočit)
            if len(ies) >= 5 and ies[0] == 0 and (ies[4] & 0x03) == 0:
                continue
            name = p.get_name() or p.get_hw_address()
            sig = p.get_strength()
            tag = "" if ies else " <small>(bez Miracast info)</small>"
            label = f"{GLib.markup_escape_text(name)}{tag}\n<small>{p.get_hw_address()}  ·  signál {sig} %</small>"
            it = self.store.append([name, p.get_hw_address(), label, sig])
            if p.get_hw_address() == sel:
                self.view.get_selection().select_iter(it)
        if len(self.store) and not self.view.get_selection().count_selected_rows():
            self.view.get_selection().select_path(Gtk.TreePath(0))

    def selected_mac(self):
        model, it = self.view.get_selection().get_selected()
        return (model[it][0], model[it][1]) if it else None

    # --- připojení
    def on_connect(self):
        if self.active or self.server:
            self.disconnect()
            return
        sel = self.selected_mac()
        if not sel:
            self.set_status("Nejdřív vyberte zařízení.")
            return
        name, mac = sel
        try:
            self.server = RtspServer(self.on_rtsp_client)
        except OSError as e:
            self.set_status(f"Nelze otevřít port {RTSP_PORT}: {e}")
            self.server = None
            return

        con = NM.SimpleConnection.new()
        s_con = NM.SettingConnection.new()
        s_con.set_property(NM.SETTING_CONNECTION_ID, f"Miracast {name}")
        s_con.set_property(NM.SETTING_CONNECTION_UUID, str(uuid.uuid4()))
        s_con.set_property(NM.SETTING_CONNECTION_TYPE, NM.SETTING_WIFI_P2P_SETTING_NAME)
        s_con.set_property(NM.SETTING_CONNECTION_AUTOCONNECT, False)
        con.add_setting(s_con)
        s_p2p = NM.SettingWifiP2P.new()
        s_p2p.set_property(NM.SETTING_WIFI_P2P_PEER, mac)
        s_p2p.set_property(NM.SETTING_WIFI_P2P_WFD_IES, GLib.Bytes.new(WFD_IES))
        con.add_setting(s_p2p)
        s_ip4 = NM.SettingIP4Config.new()
        s_ip4.set_property(NM.SETTING_IP_CONFIG_METHOD, "auto")
        con.add_setting(s_ip4)
        s_ip6 = NM.SettingIP6Config.new()
        s_ip6.set_property(NM.SETTING_IP_CONFIG_METHOD, "disabled")
        con.add_setting(s_ip6)

        self.btn.set_label("Odpojit")
        self.btn.get_style_context().remove_class("suggested-action")
        self.set_status(f"Připojuji k {name}… (na TV možná bude potřeba připojení potvrdit)")
        self.connecting_since = time.time()

        opts = GLib.Variant("a{sv}", {"persist": GLib.Variant("s", "volatile")})

        def done(client, res):
            try:
                r = client.add_and_activate_connection2_finish(res)
                ac = r[0] if isinstance(r, tuple) else r
            except GLib.Error as e:
                self.set_status(f"Připojení selhalo: {e.message}")
                self.disconnect()
                return
            self.active = ac
            ac.connect("notify::state", self.on_ac_state)
            self.on_ac_state(ac)
        self.nm.add_and_activate_connection2(con, self.p2p, "/", opts, None, done)
        GLib.timeout_add_seconds(60, self.connect_timeout)

    def connect_timeout(self):
        if self.server and not self.session:
            self.set_status("TV se do minuty nepřipojila k vysílači (RTSP). Zkuste to znovu, "
                            "případně restartujte zrcadlení na TV.")
            self.disconnect()
        return False

    def on_ac_state(self, ac, *_):
        st = ac.get_state()
        if st == NM.ActiveConnectionState.ACTIVATED:
            self.set_status("Wi-Fi Direct spojeno, čekám až se TV připojí k vysílači…")
        elif st == NM.ActiveConnectionState.DEACTIVATED:
            if self.active is ac:
                self.active = None
                self.set_status("Wi-Fi Direct spojení ukončeno.")
                self.disconnect()

    def list_windows(self):
        screen = Wnck.Screen.get_default()
        screen.force_update()
        own = self.get_window().get_xid() if self.get_window() else 0
        wins = []
        for w in screen.get_windows_stacked()[::-1]:
            if w.get_window_type() != Wnck.WindowType.NORMAL or w.is_skip_tasklist():
                continue
            if w.get_xid() == own:
                continue
            name = w.get_name() or "?"
            app = w.get_class_instance_name() or ""
            wins.append((w.get_xid(), name, app))
        return wins

    def fill_sources(self):
        self.filling = True
        active = self.mon_combo.get_active_id()
        self.mon_combo.remove_all()
        for i, m in enumerate(self.monitors):
            self.mon_combo.append(f"mon:{i}", f"🖥  Monitor {m['name']} ({m['w']}×{m['h']})"
                                  + (" – hlavní" if m["primary"] else ""))
        for xid, name, _app in self.list_windows():
            short = name if len(name) <= 60 else name[:57] + "…"
            self.mon_combo.append(f"win:{xid}", f"🗔  {short}")
        if active and not self.mon_combo.set_active_id(active):
            # sdílené okno mezitím zmizelo ze seznamu – nechat ho vybrané
            self.mon_combo.append(active, "🗔  (zavřené okno)")
            self.mon_combo.set_active_id(active)
        self.filling = False

    def on_sources_popup(self, combo, _pspec):
        if combo.get_property("popup-shown"):
            self.fill_sources()

    def current_source(self):
        sid = self.mon_combo.get_active_id() or "mon:0"
        kind, val = sid.split(":", 1)
        if kind == "win":
            return ("win", int(val))
        return ("mon", self.monitors[int(val)])

    def on_monitor_changed(self, combo):
        if getattr(self, "filling", False) or combo.get_active_id() is None:
            return
        if self.session and self.session.alive:
            self.session.set_source(self.current_source())
            log("Zdroj:", combo.get_active_text())

    def on_audio_toggled(self, btn):
        tv = btn.get_active()
        self.cfg["audio_tv"] = tv
        save_config(self.cfg)
        self.audio_router.set_remote(tv)

    def on_quality_changed(self, *_):
        self.cfg["quality"] = self.q_combo.get_active()
        self.cfg["fps60"] = self.fps_chk.get_active()
        save_config(self.cfg)

    def current_content(self):
        if self.content_btns["black"].get_active():
            return ("black",)
        if self.content_btns["image"].get_active():
            path = self.img_chooser.get_filename()
            return ("image", path) if path else ("black",)
        return ("screen",)

    def apply_content(self):
        content = self.current_content()
        if self.session and self.session.alive:
            self.session.set_content(content)
        log("Obsah na TV:", content)

    def on_content_toggled(self, btn, key):
        if not btn.get_active():
            return
        if key == "image" and not self.img_chooser.get_filename():
            self.set_status("Vyberte obrázek, zatím se zobrazuje černá.")
        self.apply_content()

    def on_image_set(self, chooser):
        self.cfg["image"] = chooser.get_filename()
        save_config(self.cfg)
        self.content_btns["image"].set_active(True)
        self.apply_content()

    def on_rtsp_client(self, sock):
        if self.session and self.session.alive:
            sock.close()
            return
        opts = {
            "source": self.current_source(),
            "max_height": (2160, 1080, 720, 480)[self.q_combo.get_active()],
            "fps60": self.fps_chk.get_active(),
            "audio": True,
            "audio_router": self.audio_router,
            "hw": self.hw_chk.get_active(),
            "content": self.current_content(),
        }
        self.session = WfdSession(sock, opts, self.set_status, self.on_session_end)
        threading.Thread(target=self.session.run, daemon=True).start()

    def on_session_end(self):
        if self.session and not self.session.alive:
            self.disconnect()
        return False

    def disconnect(self):
        sess, self.session = self.session, None
        if sess:
            sess.teardown()
        if self.server:
            self.server.close()
            self.server = None
        self.audio_router.cleanup()
        ac, self.active = self.active, None
        if ac:
            self.nm.deactivate_connection_async(ac, None, None, None)
        self.btn.set_label("Připojit")
        self.btn.get_style_context().add_class("suggested-action")
        if not self.status_lbl.get_text().startswith(("Spojení s TV skončilo", "Připojení selhalo",
                                                      "TV se do minuty")):
            self.set_status("Odpojeno.")

    def on_quit(self, *_):
        self.disconnect()
        if self.p2p:
            self.p2p.stop_find(None, None, None)
        GLib.timeout_add(300, Gtk.main_quit)


if __name__ == "__main__":
    import sys
    if "--version" in sys.argv[1:]:
        print("OknoCast", __version__)
        sys.exit(0)
    GLib.set_prgname("oknocast")
    GLib.set_application_name("OknoCast")
    Gst.init(None)
    App()
    Gtk.main()
