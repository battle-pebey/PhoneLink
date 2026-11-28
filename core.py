"""PhoneLink core: device pairing, mouse/keyboard/gamepad control, screen streaming, web server."""
import asyncio, ctypes, datetime, hashlib, hmac, io, ipaddress, json, os, secrets, socket, ssl, sys, threading, time
from concurrent.futures import ThreadPoolExecutor
from aiohttp import web, WSMsgType

HTTPS_PORT, HTTP_PORT = 8443, 8080
IS_WIN = sys.platform == "win32"
HOST = socket.gethostname()
_S = None  # the active State (set by start())


def res(*p):
    base = getattr(sys, "_MEIPASS", os.path.dirname(os.path.abspath(__file__)))
    return os.path.join(base, *p)


def data_dir():
    base = os.environ.get("APPDATA") or os.path.expanduser("~/.config")
    d = os.path.join(base, "PhoneLink")
    os.makedirs(d, exist_ok=True)
    return d


def local_ip():
    s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    try:
        s.connect(("8.8.8.8", 80))
        return s.getsockname()[0]
    except OSError:
        return "127.0.0.1"
    finally:
        s.close()


def all_ips():
    ips = {local_ip(), "127.0.0.1"}
    try:
        for a in socket.getaddrinfo(HOST, None, socket.AF_INET):
            ips.add(a[4][0])
    except OSError:
        pass
    return sorted(ips)


# ====================== Windows input ======================
if IS_WIN:
    from ctypes import wintypes
    try:
        ctypes.windll.shcore.SetProcessDpiAwareness(2)  # real pixels, matches screen capture
    except Exception:
        pass

    class POINT(ctypes.Structure):
        _fields_ = [("x", ctypes.c_long), ("y", ctypes.c_long)]

    class KEYBDINPUT(ctypes.Structure):
        _fields_ = [("wVk", wintypes.WORD), ("wScan", wintypes.WORD), ("dwFlags", wintypes.DWORD),
                    ("time", wintypes.DWORD), ("dwExtraInfo", ctypes.c_size_t)]

    class MOUSEINPUT(ctypes.Structure):
        _fields_ = [("dx", ctypes.c_long), ("dy", ctypes.c_long), ("mouseData", wintypes.DWORD),
                    ("dwFlags", wintypes.DWORD), ("time", wintypes.DWORD), ("dwExtraInfo", ctypes.c_size_t)]

    class _U(ctypes.Union):
        _fields_ = [("ki", KEYBDINPUT), ("mi", MOUSEINPUT)]

    class INPUT(ctypes.Structure):
        _fields_ = [("type", wintypes.DWORD), ("u", _U)]

VK = {"esc": 0x1B, "tab": 0x09, "enter": 0x0D, "back": 0x08, "left": 0x25, "up": 0x26,
      "right": 0x27, "down": 0x28, "win": 0x5B, "alt": 0x12, "ctrl": 0x11}


def key_tap(name):
    if not IS_WIN:
        return
    u = ctypes.windll.user32
    if name == "alttab":
        u.keybd_event(VK["alt"], 0, 0, 0); u.keybd_event(VK["tab"], 0, 0, 0)
        u.keybd_event(VK["tab"], 0, 2, 0); u.keybd_event(VK["alt"], 0, 2, 0)
    elif name in VK:
        u.keybd_event(VK[name], 0, 0, 0); u.keybd_event(VK[name], 0, 2, 0)


# Game keys use hardware scan codes (games ignore plain virtual-key events).
SC = {"x": (0x2D, False), "z": (0x2C, False), "space": (0x39, False), "insert": (0x52, True)}


def game_key(name, down):
    if not IS_WIN or name not in SC:
        return
    sc, ext = SC[name]
    i = INPUT(type=1)
    i.u.ki = KEYBDINPUT(0, sc, 0x8 | (0x1 if ext else 0) | (0 if down else 0x2), 0, 0)
    ctypes.windll.user32.SendInput(1, ctypes.byref(i), ctypes.sizeof(INPUT))


def type_text(text):
    if not IS_WIN:
        return
    for ch in text:
        for flags in (0x4, 0x4 | 0x2):  # KEYEVENTF_UNICODE down / up
            i = INPUT(type=1)
            i.u.ki = KEYBDINPUT(0, ord(ch), flags, 0, 0)
            ctypes.windll.user32.SendInput(1, ctypes.byref(i), ctypes.sizeof(INPUT))


def move_abs(nx, ny):
    if IS_WIN:
        u = ctypes.windll.user32
        u.SetCursorPos(int(max(0, min(1, nx)) * u.GetSystemMetrics(0)),
                       int(max(0, min(1, ny)) * u.GetSystemMetrics(1)))


class Mouse:
    def __init__(self):
        self.fx = self.fy = 0.0
        self.u = ctypes.windll.user32 if IS_WIN else None

    def ev(self, flags, dx=0, dy=0, data=0):
        if self.u:
            self.u.mouse_event(flags, dx, dy, data, 0)

    def move(self, dx, dy):
        self.fx += dx; self.fy += dy
        ix, iy = int(self.fx), int(self.fy)
        self.fx -= ix; self.fy -= iy
        if ix or iy:
            self.ev(0x0001, ix, iy)

    def scroll(self, dy):
        self.ev(0x0800, 0, 0, int(-dy * 3) & 0xFFFFFFFF)

    def button(self, b, down):
        self.ev({("l", True): 0x2, ("l", False): 0x4, ("r", True): 0x8, ("r", False): 0x10}[(b, down)])

    def click(self, b):
        self.button(b, True); self.button(b, False)


mouse = Mouse()

# ====================== virtual Xbox controller ======================
pad = None
PAD_ERR = ""
BTN = {}
try:
    import vgamepad as vg
    pad = vg.VX360Gamepad()
    B = vg.XUSB_BUTTON
    # Phone button -> Xbox button. (Gear up/down, handbrake and reset are keyboard keys, see SC.)
    BTN = {
        "cam": B.XUSB_GAMEPAD_B,                 # B   = BeamNG's default camera change
        "menu": B.XUSB_GAMEPAD_BACK,             # Select/Back = BeamNG's default menu
        "horn": B.XUSB_GAMEPAD_LEFT_SHOULDER,    # LB
        "lights": B.XUSB_GAMEPAD_DPAD_LEFT,
        "hazard": B.XUSB_GAMEPAD_DPAD_RIGHT,
        "ignition": B.XUSB_GAMEPAD_LEFT_THUMB,   # L3
    }
except Exception as e:
    PAD_ERR = str(e) or "ViGEmBus driver not installed"


def _notify(client, target, large, small, led, user_data):
    """Game rumble -> phone haptics."""
    S = _S
    if not S or not S.loop:
        return
    msg = json.dumps({"t": "rumble", "l": large, "s": small})
    for w in S.all_ws():
        asyncio.run_coroutine_threadsafe(w.send_str(msg), S.loop)


if pad:
    try:
        pad.register_notification(callback_function=_notify)
    except Exception:
        pass


def pad_reset():
    if pad:
        pad.reset(); pad.update()


# ====================== screen capture ======================
EX = ThreadPoolExecutor(1)
_cap = {}


def grab_frame(width=960, quality=50):
    import mss
    from PIL import Image, ImageDraw
    sct = _cap.get("s") or _cap.setdefault("s", mss.mss())
    mon = next((m for m in sct.monitors[1:] if m["left"] == 0 and m["top"] == 0), sct.monitors[1])
    shot = sct.grab(mon)
    img = Image.frombytes("RGB", shot.size, shot.bgra, "raw", "BGRX")
    h = int(shot.height * width / shot.width)
    img = img.resize((width, h), Image.BILINEAR, reducing_gap=2.0)
    if IS_WIN:
        pt = POINT()
        ctypes.windll.user32.GetCursorPos(ctypes.byref(pt))
        cx = (pt.x - mon["left"]) * width / shot.width
        cy = (pt.y - mon["top"]) * h / shot.height
        d = ImageDraw.Draw(img)
        d.ellipse([cx - 8, cy - 8, cx + 8, cy + 8], outline="white", width=2)
        d.ellipse([cx - 4, cy - 4, cx + 4, cy + 4], fill="#2f6bff")
    buf = io.BytesIO()
    img.save(buf, "JPEG", quality=quality)
    return buf.getvalue()


async def _safe_send(ws, data):
    try:
        await ws.send_bytes(data)
    except Exception:
        pass


async def screen_loop(ws, fps=60):
    """Capture as fast as the PC allows (target 60 fps); drop a frame if the phone is still receiving the last one."""
    loop = asyncio.get_running_loop()
    interval, sending = 1 / fps, None
    try:
        while not ws.closed:
            t0 = loop.time()
            data = await loop.run_in_executor(EX, grab_frame)
            if sending is None or sending.done():
                sending = asyncio.create_task(_safe_send(ws, data))
            await asyncio.sleep(max(0, interval - (loop.time() - t0)))
    except (asyncio.CancelledError, ConnectionResetError):
        pass


# ====================== pairing / device store ======================
def _h(t):
    return hashlib.sha256(t.encode()).hexdigest()


class State:
    def __init__(self, path=None):
        self.lock = threading.RLock()
        self.path = path or os.path.join(data_dir(), "devices.json")
        self.devices = {}     # id -> {name, hash, allowed, added, last_seen}
        self.online = {}      # id -> set(ws)
        self.fails = {}       # ip -> (count, since)
        self.loop = None
        self.running = False
        self.error = ""
        self.pairing = False
        self.code = None
        self.code_exp = 0
        try:
            self.devices = json.load(open(self.path))
        except Exception:
            self.devices = {}
        if not self.devices:          # first run: pairing on so you can add your phone right away
            self.set_pairing(True)

    # --- persistence
    def save(self):
        try:
            json.dump(self.devices, open(self.path, "w"), indent=1)
        except OSError:
            pass

    # --- pairing code
    def new_code(self):
        with self.lock:
            self.code = f"{secrets.randbelow(10 ** 6):06d}"
            self.code_exp = time.time() + 300

    def set_pairing(self, on):
        with self.lock:
            self.pairing = bool(on)
            if on:
                self.new_code()
            else:
                self.code = None

    def refresh_code(self):
        with self.lock:
            if self.pairing and (not self.code or time.time() > self.code_exp):
                self.new_code()

    def attempt(self, ip, code, name):
        with self.lock:
            now = time.time()
            c, t0 = self.fails.get(ip, (0, now))
            if now - t0 > 60:
                c, t0 = 0, now
            if c >= 5:
                return False, "locked"
            if not self.pairing:
                return False, "off"
            self.refresh_code()
            if not hmac.compare_digest(code.strip(), self.code or "x"):
                self.fails[ip] = (c + 1, t0)
                return False, "wrong"
            did, tok = secrets.token_hex(6), secrets.token_urlsafe(24)
            self.devices[did] = {"name": name or "Phone", "hash": _h(tok), "allowed": True,
                                 "added": now, "last_seen": now}
            self.pairing, self.code = False, None   # one phone per pairing session
            self.fails.pop(ip, None)
            self.save()
            return True, {"id": did, "token": tok, "pc": HOST}

    # --- device auth
    def verify(self, did, tok):
        with self.lock:
            d = self.devices.get(did)
            if not d or not hmac.compare_digest(d["hash"], _h(tok or "")):
                return "unknown"
            return "ok" if d["allowed"] else "blocked"

    def connect(self, did, ws):
        with self.lock:
            self.online.setdefault(did, set()).add(ws)
            self.devices[did]["last_seen"] = time.time()
            self.save()

    def disconnect(self, did, ws):
        with self.lock:
            s = self.online.get(did)
            if s:
                s.discard(ws)
                if not s:
                    del self.online[did]
            if did in self.devices:
                self.devices[did]["last_seen"] = time.time()
                self.save()

    def all_ws(self):
        with self.lock:
            return [w for s in self.online.values() for w in s]

    def kick(self, did):
        with self.lock:
            for w in list(self.online.get(did, ())):
                if self.loop:
                    asyncio.run_coroutine_threadsafe(w.close(), self.loop)

    def set_allowed(self, did, allowed):
        with self.lock:
            if did in self.devices:
                self.devices[did]["allowed"] = bool(allowed)
                self.save()
        if not allowed:
            self.kick(did)

    def remove(self, did):
        self.kick(did)
        with self.lock:
            self.devices.pop(did, None)
            self.save()

    def snapshot(self):
        with self.lock:
            return [(i, d["name"], d["allowed"], i in self.online, d["last_seen"])
                    for i, d in sorted(self.devices.items(), key=lambda kv: kv[1]["added"])]


# ====================== TLS certificate (kept between runs so trust persists) ======================
def ensure_cert():
    d = data_dir()
    cp, kp, dp, ipf = (os.path.join(d, n) for n in ("cert.pem", "key.pem", "cert.cer", "ips.txt"))
    ips = all_ips()
    try:
        if open(ipf).read() == ",".join(ips) and os.path.exists(cp) and os.path.exists(kp):
            return cp, kp, dp
    except OSError:
        pass
    from cryptography import x509
    from cryptography.hazmat.primitives import hashes, serialization
    from cryptography.hazmat.primitives.asymmetric import rsa
    from cryptography.x509.oid import ExtendedKeyUsageOID, NameOID
    key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    name = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, "PhoneLink")])
    now = datetime.datetime.utcnow()
    san = [x509.IPAddress(ipaddress.ip_address(i)) for i in ips] + [x509.DNSName("localhost"), x509.DNSName(HOST)]
    cert = (x509.CertificateBuilder().subject_name(name).issuer_name(name).public_key(key.public_key())
            .serial_number(x509.random_serial_number())
            .not_valid_before(now - datetime.timedelta(days=1)).not_valid_after(now + datetime.timedelta(days=800))
            .add_extension(x509.SubjectAlternativeName(san), False)
            .add_extension(x509.BasicConstraints(ca=True, path_length=None), True)
            .add_extension(x509.KeyUsage(True, False, True, False, False, True, False, False, False), True)
            .add_extension(x509.ExtendedKeyUsage([ExtendedKeyUsageOID.SERVER_AUTH]), False)
            .sign(key, hashes.SHA256()))
    open(cp, "wb").write(cert.public_bytes(serialization.Encoding.PEM))
    open(dp, "wb").write(cert.public_bytes(serialization.Encoding.DER))
    open(kp, "wb").write(key.private_bytes(serialization.Encoding.PEM, serialization.PrivateFormat.TraditionalOpenSSL,
                                           serialization.NoEncryption()))
    open(ipf, "w").write(",".join(ips))
    return cp, kp, dp


# ====================== web apps ======================
def make_app(S):
    async def index(r):
        return web.FileResponse(res("web", "index.html"), headers={"Cache-Control": "no-store"})

    async def pair(r):
        try:
            j = await r.json()
        except Exception:
            return web.json_response({"ok": False, "why": "bad"}, status=400)
        ok, info = S.attempt(r.remote or "?", str(j.get("code", "")), str(j.get("name", "Phone"))[:30])
        if ok:
            return web.json_response({"ok": True, **info})
        return web.json_response({"ok": False, "why": info}, status=403)

    async def ws_handler(r):
        S.loop = asyncio.get_running_loop()
        ws = web.WebSocketResponse(heartbeat=20)
        await ws.prepare(r)
        did = r.query.get("id", "")
        st = S.verify(did, r.query.get("token", ""))
        if st != "ok":
            await ws.send_json({"t": "auth", "ok": False, "why": st})
            await ws.close()
            return ws
        S.connect(did, ws)
        await ws.send_json({"t": "auth", "ok": True, "pc": HOST, "gamepad": pad is not None})
        screen_task = None
        held = set()
        try:
            async for msg in ws:
                if msg.type != WSMsgType.TEXT:
                    continue
                m = json.loads(msg.data)
                t = m.get("t")
                if t == "move":
                    mouse.move(m["dx"], m["dy"])
                elif t == "scroll":
                    mouse.scroll(m["dy"])
                elif t == "click":
                    mouse.click(m["b"])
                elif t == "btn":
                    mouse.button(m["b"], m["d"])
                elif t == "abs":
                    move_abs(m["x"], m["y"])
                elif t == "text":
                    type_text(m["s"])
                elif t == "key":
                    key_tap(m["k"])
                elif t == "screen":
                    if m["on"] and not screen_task:
                        screen_task = asyncio.create_task(screen_loop(ws))
                    elif not m["on"] and screen_task:
                        screen_task.cancel(); screen_task = None
                elif t == "gkey":
                    game_key(m["k"], bool(m["d"]))
                    (held.add if m["d"] else held.discard)(m["k"])
                elif t == "pad" and pad:
                    pad.left_joystick_float(x_value_float=max(-1, min(1, m["s"])), y_value_float=0)
                    pad.right_trigger_float(value_float=max(0, min(1, m["th"])))
                    pad.left_trigger_float(value_float=max(0, min(1, m["br"])))
                    pad.update()
                elif t == "gbtn" and pad and m["n"] in BTN:
                    (pad.press_button if m["d"] else pad.release_button)(button=BTN[m["n"]])
                    pad.update()
        finally:
            if screen_task:
                screen_task.cancel()
            for k in held:
                game_key(k, False)   # never leave a key stuck down
            S.disconnect(did, ws)
            pad_reset()
        return ws

    app = web.Application()
    app.add_routes([web.get("/", index), web.post("/pair", pair), web.get("/ws", ws_handler)])
    app.router.add_static("/", res("web"), show_index=False)
    return app


def make_helper_app(S, der_path):
    """Plain-HTTP landing page: opens the real app and offers the certificate (public, harmless)."""
    ip = local_ip()
    page = f"""<!doctype html><meta name=viewport content="width=device-width,initial-scale=1">
<title>PhoneLink</title><body style="font-family:-apple-system,system-ui,sans-serif;background:#0e1013;color:#e8eaed;padding:24px;max-width:520px;margin:auto">
<h1>PhoneLink</h1><p>Connected to <b>{HOST}</b>.</p>
<p><a href="https://{ip}:{HTTPS_PORT}/" style="display:block;background:#2f6bff;color:#fff;padding:16px;border-radius:14px;text-align:center;font-weight:700;text-decoration:none">Open PhoneLink</a></p>
<p style="color:#9aa0a6;font-size:14px">Safari will warn once because the PC made its own certificate: tap <b>Show Details</b> then <b>visit this website</b>.</p>
<h3>Optional: remove the warning for good</h3>
<ol style="color:#c8ccd0;font-size:14px;line-height:1.5"><li><a href="/cert.cer" style="color:#6aa0ff">Download the certificate</a> and tap Allow.</li>
<li>Settings &rarr; Profile Downloaded &rarr; Install.</li>
<li>Settings &rarr; General &rarr; About &rarr; Certificate Trust Settings &rarr; turn on PhoneLink.</li></ol>
<p style="color:#9aa0a6;font-size:13px">Do this before adding the app to your Home Screen so the Home Screen app opens without warnings.</p></body>"""

    async def home(r):
        return web.Response(text=page, content_type="text/html")

    async def cer(r):
        return web.FileResponse(der_path, headers={"Content-Type": "application/x-x509-ca-cert"})

    app = web.Application()
    app.add_routes([web.get("/", home), web.get("/cert.cer", cer)])
    return app


def serve_forever(S):
    async def main():
        S.loop = asyncio.get_running_loop()
        cert, key, der = ensure_cert()
        ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
        ctx.load_cert_chain(cert, key)
        r1 = web.AppRunner(make_app(S)); await r1.setup()
        await web.TCPSite(r1, "0.0.0.0", HTTPS_PORT, ssl_context=ctx).start()
        r2 = web.AppRunner(make_helper_app(S, der)); await r2.setup()
        await web.TCPSite(r2, "0.0.0.0", HTTP_PORT).start()
        S.running = True
        await asyncio.Event().wait()

    try:
        asyncio.run(main())
    except Exception as e:
        S.error = str(e)


def start(S):
    global _S
    _S = S
    threading.Thread(target=serve_forever, args=(S,), daemon=True).start()
