"""PhoneLink PC server: touchpad, scroll wheel and gyro steering (virtual Xbox 360 pad) for BeamNG.drive."""
import asyncio, ctypes, datetime, io, ipaddress, json, os, random, socket, ssl, sys, tempfile
from concurrent.futures import ThreadPoolExecutor
from ctypes import wintypes
from aiohttp import web, WSMsgType

PORT = 8443
PIN = f"{random.randint(0, 9999):04d}"
IS_WIN = sys.platform == "win32"


def res(name):
    base = getattr(sys, "_MEIPASS", os.path.dirname(os.path.abspath(__file__)))
    return os.path.join(base, name)


def local_ip():
    s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    try:
        s.connect(("8.8.8.8", 80))
        return s.getsockname()[0]
    except OSError:
        return "127.0.0.1"
    finally:
        s.close()


# ---------- mouse ----------
if IS_WIN:
    try:
        ctypes.windll.shcore.SetProcessDpiAwareness(2)  # match real pixels used by screen capture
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
        u.keybd_event(VK["alt"], 0, 0, 0)
        u.keybd_event(VK["tab"], 0, 0, 0)
        u.keybd_event(VK["tab"], 0, 2, 0)
        u.keybd_event(VK["alt"], 0, 2, 0)
    elif name in VK:
        u.keybd_event(VK[name], 0, 0, 0)
        u.keybd_event(VK[name], 0, 2, 0)


def type_text(text):
    if not IS_WIN:
        return
    for ch in text:
        for flags in (0x4, 0x4 | 0x2):  # KEYEVENTF_UNICODE down, up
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
        self.fx += dx
        self.fy += dy
        ix, iy = int(self.fx), int(self.fy)
        self.fx -= ix
        self.fy -= iy
        if ix or iy:
            self.ev(0x0001, ix, iy)

    def scroll(self, dy):
        self.ev(0x0800, 0, 0, int(-dy * 3) & 0xFFFFFFFF)

    def button(self, b, down):
        flags = {("l", True): 0x2, ("l", False): 0x4, ("r", True): 0x8, ("r", False): 0x10}
        self.ev(flags[(b, down)])

    def click(self, b):
        self.button(b, True)
        self.button(b, False)


mouse = Mouse()

# ---------- virtual gamepad ----------
pad = None
try:
    import vgamepad as vg
    pad = vg.VX360Gamepad()
except Exception as e:  # ViGEmBus missing or not Windows
    vg = None
    print(f"[!] Virtual gamepad unavailable ({e}). Touchpad will still work.")

BTN = {}
if vg:
    B = vg.XUSB_BUTTON
    BTN = {"up": B.XUSB_GAMEPAD_RIGHT_SHOULDER, "down": B.XUSB_GAMEPAD_LEFT_SHOULDER,
           "hand": B.XUSB_GAMEPAD_A, "reset": B.XUSB_GAMEPAD_Y, "cam": B.XUSB_GAMEPAD_RIGHT_THUMB,
           "dpad_up": B.XUSB_GAMEPAD_DPAD_UP, "dpad_down": B.XUSB_GAMEPAD_DPAD_DOWN}


CLIENTS = set()
LOOP = None


def _notify(client, target, large, small, led, user_data):
    # game rumble -> phone haptics
    if LOOP is None:
        return
    msg = json.dumps({"t": "rumble", "l": large, "s": small})
    for w in list(CLIENTS):
        asyncio.run_coroutine_threadsafe(w.send_str(msg), LOOP)


if pad:
    try:
        pad.register_notification(callback_function=_notify)
    except Exception as e:
        print(f"[!] Rumble forwarding unavailable ({e})")


def pad_reset():
    if pad:
        pad.reset()
        pad.update()


# ---------- screen capture ----------
EX = ThreadPoolExecutor(1)
_state = {}


def grab_frame(width=1000, quality=55):
    import mss
    from PIL import Image, ImageDraw
    sct = _state.get("s") or _state.setdefault("s", mss.mss())
    mon = next((m for m in sct.monitors[1:] if m["left"] == 0 and m["top"] == 0), sct.monitors[1])
    shot = sct.grab(mon)
    img = Image.frombytes("RGB", shot.size, shot.bgra, "raw", "BGRX")
    h = int(shot.height * width / shot.width)
    img = img.resize((width, h), Image.BILINEAR)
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


async def screen_loop(ws):
    loop = asyncio.get_running_loop()
    try:
        while not ws.closed:
            t0 = loop.time()
            data = await loop.run_in_executor(EX, grab_frame)
            await ws.send_bytes(data)
            await asyncio.sleep(max(0, 1 / 15 - (loop.time() - t0)))
    except (asyncio.CancelledError, ConnectionResetError):
        pass


# ---------- web ----------
async def index(request):
    return web.FileResponse(res("index.html"))


async def ws_handler(request):
    if request.query.get("pin") != PIN:
        return web.Response(status=403, text="Bad PIN")
    global LOOP
    LOOP = asyncio.get_running_loop()
    ws = web.WebSocketResponse()
    await ws.prepare(request)
    CLIENTS.add(ws)
    screen_task = None
    print("[+] Phone connected")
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
            elif t == "pad" and pad:
                pad.left_joystick_float(x_value_float=max(-1, min(1, m["s"])), y_value_float=0)
                pad.right_trigger_float(value_float=max(0, min(1, m["th"])))
                pad.left_trigger_float(value_float=max(0, min(1, m["br"])))
                pad.update()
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
                    screen_task.cancel()
                    screen_task = None
            elif t == "gbtn" and pad and m["n"] in BTN:
                (pad.press_button if m["d"] else pad.release_button)(button=BTN[m["n"]])
                pad.update()
    finally:
        CLIENTS.discard(ws)
        if screen_task:
            screen_task.cancel()
        pad_reset()
        print("[-] Phone disconnected")
    return ws


def make_cert(ip):
    from cryptography import x509
    from cryptography.hazmat.primitives import hashes, serialization
    from cryptography.hazmat.primitives.asymmetric import rsa
    from cryptography.x509.oid import NameOID
    key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    name = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, "PhoneLink")])
    now = datetime.datetime.utcnow()
    cert = (x509.CertificateBuilder().subject_name(name).issuer_name(name)
            .public_key(key.public_key()).serial_number(x509.random_serial_number())
            .not_valid_before(now - datetime.timedelta(days=1))
            .not_valid_after(now + datetime.timedelta(days=825))
            .add_extension(x509.SubjectAlternativeName([x509.IPAddress(ipaddress.ip_address(ip)),
                                                        x509.DNSName("localhost")]), False)
            .sign(key, hashes.SHA256()))
    d = tempfile.mkdtemp()
    cp, kp = os.path.join(d, "c.pem"), os.path.join(d, "k.pem")
    open(cp, "wb").write(cert.public_bytes(serialization.Encoding.PEM))
    open(kp, "wb").write(key.private_bytes(serialization.Encoding.PEM,
                                           serialization.PrivateFormat.TraditionalOpenSSL,
                                           serialization.NoEncryption()))
    return cp, kp


def main():
    ip = local_ip()
    cp, kp = make_cert(ip)
    ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    ctx.load_cert_chain(cp, kp)
    url = f"https://{ip}:{PORT}/?pin={PIN}"
    print("\n=== PhoneLink ===")
    print("Open this on your phone (same Wi-Fi):\n  " + url)
    try:
        import qrcode
        q = qrcode.QRCode(border=1)
        q.add_data(url)
        q.print_ascii(invert=True)
    except Exception:
        pass
    print("Safari will warn about the certificate: Show Details > visit website.\n")
    app = web.Application()
    app.add_routes([web.get("/", index), web.get("/ws", ws_handler)])
    web.run_app(app, host="0.0.0.0", port=PORT, ssl_context=ctx, print=None)


if __name__ == "__main__":
    main()
