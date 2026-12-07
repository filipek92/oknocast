"""Snímání části X obrazovky se zmenšením na GPU (XRender) a kopií přes MIT-SHM.

Proč: ximagesrc kopíruje celý 4K monitor přes X server, což ho (jednovláknový
Xorg) vytíží natolik, že se seká celá plocha. Tady se monitor nejdřív zmenší
grafickou kartou (glamor) do pixmapy ve výstupním rozlišení a teprve ta malá
pixmapa se čte do sdílené paměti. Kurzor se dokresluje taky přes XRender.
"""
import ctypes as C
import ctypes.util

import numpy as np

x11 = C.CDLL(ctypes.util.find_library("X11"))
xext = C.CDLL(ctypes.util.find_library("Xext"))
xr = C.CDLL(ctypes.util.find_library("Xrender"))
xfx = C.CDLL(ctypes.util.find_library("Xfixes"))
libc = C.CDLL(ctypes.util.find_library("c"), use_errno=True)

XID = C.c_ulong
Fixed = C.c_int32


class XRenderPictureAttributes(C.Structure):
    _fields_ = [("repeat", C.c_int), ("alpha_map", XID), ("alpha_x_origin", C.c_int),
                ("alpha_y_origin", C.c_int), ("clip_x_origin", C.c_int),
                ("clip_y_origin", C.c_int), ("clip_mask", XID),
                ("graphics_exposures", C.c_int), ("subwindow_mode", C.c_int),
                ("poly_edge", C.c_int), ("poly_mode", C.c_int), ("dither", XID),
                ("component_alpha", C.c_int)]


class XTransform(C.Structure):
    _fields_ = [("m", (Fixed * 3) * 3)]


class XRenderColor(C.Structure):
    _fields_ = [("red", C.c_ushort), ("green", C.c_ushort), ("blue", C.c_ushort),
                ("alpha", C.c_ushort)]


class XShmSegmentInfo(C.Structure):
    _fields_ = [("shmseg", XID), ("shmid", C.c_int), ("shmaddr", C.c_void_p),
                ("readOnly", C.c_int)]


class XImage(C.Structure):  # jen začátek struktury, který potřebujeme
    _fields_ = [("width", C.c_int), ("height", C.c_int), ("xoffset", C.c_int),
                ("format", C.c_int), ("data", C.c_void_p), ("byte_order", C.c_int),
                ("bitmap_unit", C.c_int), ("bitmap_bit_order", C.c_int),
                ("bitmap_pad", C.c_int), ("depth", C.c_int), ("bytes_per_line", C.c_int),
                ("bits_per_pixel", C.c_int)]


class XWindowAttributes(C.Structure):
    _fields_ = [("x", C.c_int), ("y", C.c_int), ("width", C.c_int), ("height", C.c_int),
                ("border_width", C.c_int), ("depth", C.c_int), ("visual", C.c_void_p),
                ("root", XID), ("class_", C.c_int), ("bit_gravity", C.c_int),
                ("win_gravity", C.c_int), ("backing_store", C.c_int),
                ("backing_planes", C.c_ulong), ("backing_pixel", C.c_ulong),
                ("save_under", C.c_int), ("colormap", XID), ("map_installed", C.c_int),
                ("map_state", C.c_int), ("all_event_masks", C.c_long),
                ("your_event_mask", C.c_long), ("do_not_propagate_mask", C.c_long),
                ("override_redirect", C.c_int), ("screen", C.c_void_p)]


class XFixesCursorImage(C.Structure):
    _fields_ = [("x", C.c_short), ("y", C.c_short), ("width", C.c_ushort),
                ("height", C.c_ushort), ("xhot", C.c_ushort), ("yhot", C.c_ushort),
                ("cursor_serial", C.c_ulong), ("pixels", C.POINTER(C.c_ulong)),
                ("atom", XID), ("name", C.c_char_p)]


def _sig(lib, name, res, *args):
    f = getattr(lib, name)
    f.restype = res
    f.argtypes = list(args)
    return f


VP = C.c_void_p
XOpenDisplay = _sig(x11, "XOpenDisplay", VP, C.c_char_p)
XCloseDisplay = _sig(x11, "XCloseDisplay", C.c_int, VP)
XDefaultScreen = _sig(x11, "XDefaultScreen", C.c_int, VP)
XRootWindow = _sig(x11, "XRootWindow", XID, VP, C.c_int)
XDefaultVisual = _sig(x11, "XDefaultVisual", VP, VP, C.c_int)
XDefaultDepth = _sig(x11, "XDefaultDepth", C.c_int, VP, C.c_int)
XCreatePixmap = _sig(x11, "XCreatePixmap", XID, VP, XID, C.c_uint, C.c_uint, C.c_uint)
XFreePixmap = _sig(x11, "XFreePixmap", C.c_int, VP, XID)
XCreateGC = _sig(x11, "XCreateGC", VP, VP, XID, C.c_ulong, VP)
XFreeGC = _sig(x11, "XFreeGC", C.c_int, VP, VP)
XCreateImage = _sig(x11, "XCreateImage", C.POINTER(XImage), VP, VP, C.c_uint, C.c_int,
                    C.c_int, C.c_char_p, C.c_uint, C.c_uint, C.c_int, C.c_int)
XPutImage = _sig(x11, "XPutImage", C.c_int, VP, XID, VP, C.POINTER(XImage), C.c_int,
                 C.c_int, C.c_int, C.c_int, C.c_uint, C.c_uint)
XFree = _sig(x11, "XFree", C.c_int, VP)
XSync = _sig(x11, "XSync", C.c_int, VP, C.c_int)
XGetWindowAttributes = _sig(x11, "XGetWindowAttributes", C.c_int, VP, XID,
                            C.POINTER(XWindowAttributes))
XTranslateCoordinates = _sig(x11, "XTranslateCoordinates", C.c_int, VP, XID, XID, C.c_int,
                             C.c_int, C.POINTER(C.c_int), C.POINTER(C.c_int),
                             C.POINTER(XID))
ERROR_HANDLER = C.CFUNCTYPE(C.c_int, VP, VP)
XSetErrorHandler = _sig(x11, "XSetErrorHandler", VP, ERROR_HANDLER)
_x_errors = [0]


@ERROR_HANDLER
def _on_x_error(_dpy, _ev):
    # Výchozí handler by při chybě (např. zavřené sdílené okno) ukončil celý proces.
    _x_errors[0] += 1
    return 0


XSetErrorHandler(_on_x_error)
IsViewable = 2

XRenderFindVisualFormat = _sig(xr, "XRenderFindVisualFormat", VP, VP, VP)
XRenderFindStandardFormat = _sig(xr, "XRenderFindStandardFormat", VP, VP, C.c_int)
XRenderCreatePicture = _sig(xr, "XRenderCreatePicture", XID, VP, XID, VP, C.c_ulong,
                            C.POINTER(XRenderPictureAttributes))
XRenderFreePicture = _sig(xr, "XRenderFreePicture", None, VP, XID)
XRenderSetPictureTransform = _sig(xr, "XRenderSetPictureTransform", None, VP, XID,
                                  C.POINTER(XTransform))
XRenderSetPictureFilter = _sig(xr, "XRenderSetPictureFilter", None, VP, XID, C.c_char_p,
                               VP, C.c_int)
XRenderComposite = _sig(xr, "XRenderComposite", None, VP, C.c_int, XID, XID, XID,
                        C.c_int, C.c_int, C.c_int, C.c_int, C.c_int, C.c_int,
                        C.c_uint, C.c_uint)
XRenderFillRectangle = _sig(xr, "XRenderFillRectangle", None, VP, C.c_int, XID,
                            C.POINTER(XRenderColor), C.c_int, C.c_int, C.c_uint, C.c_uint)

XShmCreateImage = _sig(xext, "XShmCreateImage", C.POINTER(XImage), VP, VP, C.c_uint,
                       C.c_int, C.c_char_p, C.POINTER(XShmSegmentInfo), C.c_uint, C.c_uint)
XShmAttach = _sig(xext, "XShmAttach", C.c_int, VP, C.POINTER(XShmSegmentInfo))
XShmDetach = _sig(xext, "XShmDetach", C.c_int, VP, C.POINTER(XShmSegmentInfo))
XShmGetImage = _sig(xext, "XShmGetImage", C.c_int, VP, XID, C.POINTER(XImage), C.c_int,
                    C.c_int, C.c_ulong)
XFixesGetCursorImage = _sig(xfx, "XFixesGetCursorImage", C.POINTER(XFixesCursorImage), VP)

shmget = _sig(libc, "shmget", C.c_int, C.c_int, C.c_size_t, C.c_int)
shmat = _sig(libc, "shmat", VP, C.c_int, VP, C.c_int)
shmdt = _sig(libc, "shmdt", C.c_int, VP)
shmctl = _sig(libc, "shmctl", C.c_int, C.c_int, C.c_int, VP)

ZPixmap = 2
IPC_PRIVATE, IPC_CREAT, IPC_RMID = 0, 0o1000, 0
CPSubwindowMode = 1 << 8
IncludeInferiors = 1
PictOpSrc, PictOpOver = 1, 3
PictStandardARGB32, PictStandardRGB24 = 0, 1
ALL_PLANES = 0xFFFFFFFF


def _fixed(v):
    return int(round(v * 65536))


class ScreenGrabber:
    """grab() vrací bytes BGRx o velikosti width*height*4 (jen v jednom vlákně)."""

    def __init__(self, width, height, region, show_cursor=True):
        self.w, self.h = width, height
        self.show_cursor = show_cursor
        self.dpy = XOpenDisplay(None)
        if not self.dpy:
            raise RuntimeError("Nelze otevřít X display")
        scr = XDefaultScreen(self.dpy)
        self.root = XRootWindow(self.dpy, scr)
        self.visual = XDefaultVisual(self.dpy, scr)
        depth = XDefaultDepth(self.dpy, scr)
        vfmt = XRenderFindVisualFormat(self.dpy, self.visual)

        self.root_pic = self._window_picture(self.root, vfmt)
        self.src = self.root_pic
        self.win = None
        self.win_pic = None
        self.status = "ok"
        self.frame_no = 0

        self.pix = XCreatePixmap(self.dpy, self.root, width, height, depth)
        self.dst = XRenderCreatePicture(self.dpy, self.pix, vfmt, 0, None)

        self.shm = XShmSegmentInfo()
        self.img = XShmCreateImage(self.dpy, self.visual, depth, ZPixmap, None,
                                   C.byref(self.shm), width, height)
        size = self.img.contents.bytes_per_line * height
        self.shm.shmid = shmget(IPC_PRIVATE, size, IPC_CREAT | 0o600)
        if self.shm.shmid < 0:
            raise OSError(C.get_errno(), "shmget selhalo")
        self.shm.shmaddr = shmat(self.shm.shmid, None, 0)
        self.img.contents.data = self.shm.shmaddr
        self.shm.readOnly = 0
        XShmAttach(self.dpy, C.byref(self.shm))
        XSync(self.dpy, 0)
        shmctl(self.shm.shmid, IPC_RMID, None)  # uvolní se po odpojení
        self.size = size
        self.argb = XRenderFindStandardFormat(self.dpy, PictStandardARGB32)
        self.cur_serial = None
        self.cur_pic = None
        self.cur_pix = None
        self.set_region(*region)

    def _window_picture(self, xid, fmt):
        pa = XRenderPictureAttributes(subwindow_mode=IncludeInferiors)
        pic = XRenderCreatePicture(self.dpy, xid, fmt, CPSubwindowMode, C.byref(pa))
        XRenderSetPictureFilter(self.dpy, pic, b"good", None, 0)
        return pic

    def _drop_window(self):
        if self.win_pic:
            XRenderFreePicture(self.dpy, self.win_pic)
        self.win = self.win_pic = None
        self.src = self.root_pic

    def set_region(self, x, y, w, h):
        """Sdílí obdélník plochy (monitor)."""
        self._drop_window()
        self.status = "ok"
        self._setup(x, y, w, h, x, y)

    def set_window(self, xid):
        """Sdílí jedno okno (i když je překryté jinými okny)."""
        self._drop_window()
        self.win = xid
        _x_errors[0] = 0
        attrs = XWindowAttributes()
        ok = XGetWindowAttributes(self.dpy, xid, C.byref(attrs))
        XSync(self.dpy, 0)
        if not ok or _x_errors[0]:
            self.win = None
            self.status = "gone"
            self._clear()
            return
        fmt = XRenderFindVisualFormat(self.dpy, attrs.visual)
        self.win_pic = self._window_picture(xid, fmt)
        self.src = self.win_pic
        self.win_geom = None
        self._update_window_geometry()

    def _update_window_geometry(self):
        _x_errors[0] = 0
        attrs = XWindowAttributes()
        ok = XGetWindowAttributes(self.dpy, self.win, C.byref(attrs))
        ax, ay, child = C.c_int(), C.c_int(), XID()
        XTranslateCoordinates(self.dpy, self.win, self.root, 0, 0, C.byref(ax), C.byref(ay),
                              C.byref(child))
        XSync(self.dpy, 0)
        if not ok or _x_errors[0]:
            self._drop_window()
            self.status = "gone"
            self._clear()
            return
        self.status = "ok" if attrs.map_state == IsViewable else "hidden"
        geom = (ax.value, ay.value, attrs.width, attrs.height)
        if geom[2:] != (self.win_geom or (0, 0, 0, 0))[2:]:
            self._setup(0, 0, attrs.width, attrs.height, ax.value, ay.value)
        self.win_geom = geom
        self.rx, self.ry = ax.value, ay.value  # pro kurzor

    def _clear(self):
        black = XRenderColor(0, 0, 0, 0xFFFF)
        XRenderFillRectangle(self.dpy, PictOpSrc, self.dst, C.byref(black), 0, 0, self.w, self.h)

    def _setup(self, x, y, w, h, abs_x, abs_y):
        """x, y = počátek v souřadnicích zdrojového obrázku, abs_* = poloha na ploše."""
        self.rx, self.ry, self.rw, self.rh = abs_x, abs_y, w, h
        self.scale = max(w / self.w, h / self.h)
        self.dw = max(1, min(self.w, round(w / self.scale)))
        self.dh = max(1, min(self.h, round(h / self.scale)))
        self.dx = (self.w - self.dw) // 2
        self.dy = (self.h - self.dh) // 2
        t = XTransform()
        t.m[0][0], t.m[0][2] = _fixed(self.scale), _fixed(x)
        t.m[1][1], t.m[1][2] = _fixed(self.scale), _fixed(y)
        t.m[2][2] = _fixed(1)
        XRenderSetPictureTransform(self.dpy, self.src, C.byref(t))
        self.cur_serial = None  # kurzor přeškálovat
        self._clear()

    def _update_cursor(self, ci):
        if self.cur_pic:
            XRenderFreePicture(self.dpy, self.cur_pic)
            XFreePixmap(self.dpy, self.cur_pix)
            self.cur_pic = None
        w, h = ci.width, ci.height
        if not w or not h:
            return
        px = np.ctypeslib.as_array(ci.pixels, shape=(w * h,)).astype(np.uint32)
        data = px.tobytes()
        self.cur_pix = XCreatePixmap(self.dpy, self.root, w, h, 32)
        gc = XCreateGC(self.dpy, self.cur_pix, 0, None)
        im = XCreateImage(self.dpy, self.visual, 32, ZPixmap, 0, data, w, h, 32, 0)
        XPutImage(self.dpy, self.cur_pix, gc, im, 0, 0, 0, 0, w, h)
        XFree(im)
        XFreeGC(self.dpy, gc)
        self.cur_pic = XRenderCreatePicture(self.dpy, self.cur_pix, self.argb, 0, None)
        XRenderSetPictureFilter(self.dpy, self.cur_pic, b"good", None, 0)
        t = XTransform()
        t.m[0][0] = t.m[1][1] = _fixed(self.scale)
        t.m[2][2] = _fixed(1)
        XRenderSetPictureTransform(self.dpy, self.cur_pic, C.byref(t))
        self.cur_size = (w, h)

    def grab(self):
        self.frame_no += 1
        if self.win is not None:
            if self.frame_no % 10 == 0:
                self._update_window_geometry()
            if self.win is not None and self.status == "ok":
                # okna s průhledností (stíny) skládat přes černou
                self._clear()
                XRenderComposite(self.dpy, PictOpOver, self.src, 0, self.dst, 0, 0, 0, 0,
                                 self.dx, self.dy, self.dw, self.dh)
        elif self.status == "ok":
            XRenderComposite(self.dpy, PictOpSrc, self.src, 0, self.dst, 0, 0, 0, 0,
                             self.dx, self.dy, self.dw, self.dh)
        # status "gone": sdílené okno zaniklo -> zůstává černá (nikdy ne zbytek plochy)
        if self.show_cursor and self.status == "ok":
            cip = XFixesGetCursorImage(self.dpy)
            if cip:
                ci = cip.contents
                if ci.cursor_serial != self.cur_serial:
                    self.cur_serial = ci.cursor_serial
                    self._update_cursor(ci)
                cx, cy = ci.x - ci.xhot, ci.y - ci.yhot
                XFree(cip)
                if self.cur_pic and self.rx - 64 <= cx < self.rx + self.rw and \
                        self.ry - 64 <= cy < self.ry + self.rh:
                    w, h = self.cur_size
                    XRenderComposite(self.dpy, PictOpOver, self.cur_pic, 0, self.dst, 0, 0,
                                     0, 0, self.dx + round((cx - self.rx) / self.scale),
                                     self.dy + round((cy - self.ry) / self.scale),
                                     max(1, round(w / self.scale)), max(1, round(h / self.scale)))
        XShmGetImage(self.dpy, self.pix, self.img, 0, 0, ALL_PLANES)
        return C.string_at(self.shm.shmaddr, self.size)

    def close(self):
        if not self.dpy:
            return
        XShmDetach(self.dpy, C.byref(self.shm))
        XSync(self.dpy, 0)
        shmdt(self.shm.shmaddr)
        XCloseDisplay(self.dpy)
        self.dpy = None
