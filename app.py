"""PhoneLink for Windows: desktop window with pairing status, pairing code, QR and device list."""
import os, sys, time
if sys.stdout is None:
    sys.stdout = open(os.devnull, "w")
if sys.stderr is None:
    sys.stderr = open(os.devnull, "w")
import tkinter as tk
from tkinter import ttk, messagebox
from PIL import Image, ImageDraw, ImageTk
import core

BG, CARD, LINE, FG, DIM = "#0e1013", "#171b21", "#2a3039", "#e8eaed", "#9aa0a6"
BLUE, GREEN, AMBER, RED = "#2f6bff", "#2ecc71", "#f5a623", "#e5484d"


def make_qr(url, size=190):
    import qrcode
    q = qrcode.QRCode(border=2, box_size=8)
    q.add_data(url); q.make(fit=True)
    img = q.make_image(fill_color="black", back_color="white")
    img = img.get_image() if hasattr(img, "get_image") else img
    return img.convert("RGB").resize((size, size), Image.NEAREST)


def app_icon(n=64):
    im = Image.new("RGBA", (n, n), (0, 0, 0, 0))
    d = ImageDraw.Draw(im)
    d.rounded_rectangle([0, 0, n - 1, n - 1], radius=n // 4, fill=BLUE)
    c, r, w = n / 2, n * 0.3, max(2, n // 14)
    d.ellipse([c - r, c - r, c + r, c + r], outline="white", width=w)
    d.line([c - r, c, c + r, c], fill="white", width=w)
    d.line([c, c, c, c + r], fill="white", width=w)
    return im


class App(tk.Tk):
    def __init__(self):
        super().__init__()
        self.title("PhoneLink")
        self.configure(bg=BG)
        self.geometry("500x760")
        self.minsize(480, 700)
        src = Image.open(core.res("web", "icon-192.png")).convert("RGBA")
        self._icon = ImageTk.PhotoImage(src.resize((44, 44), Image.LANCZOS))
        self._winicon = ImageTk.PhotoImage(src.resize((64, 64), Image.LANCZOS))
        self.iconphoto(True, self._winicon)
        self.S = core.State()
        core.start(self.S)
        self.ip = core.local_ip()
        self._qr_img = None
        self._dev_sig = None
        self._tick = 0
        self._style()
        self._build()
        self.protocol("WM_DELETE_WINDOW", self._quit)
        self._poll()

    # ---------- UI ----------
    def _style(self):
        st = ttk.Style(self)
        st.theme_use("clam")
        st.configure("Treeview", background=CARD, fieldbackground=CARD, foreground=FG, rowheight=32,
                     borderwidth=0, font=("Segoe UI", 10))
        st.configure("Treeview.Heading", background=LINE, foreground=FG, relief="flat", font=("Segoe UI", 9, "bold"))
        st.map("Treeview", background=[("selected", BLUE)], foreground=[("selected", "white")])

    def card(self, parent, title):
        outer = tk.Frame(parent, bg=CARD, highlightbackground=LINE, highlightthickness=1)
        outer.pack(fill="x", padx=16, pady=(0, 12))
        tk.Label(outer, text=title.upper(), bg=CARD, fg=DIM, font=("Segoe UI", 8, "bold")).pack(anchor="w", padx=14, pady=(10, 4))
        inner = tk.Frame(outer, bg=CARD)
        inner.pack(fill="x", padx=14, pady=(0, 12))
        return inner

    def btn(self, parent, text, cmd, bg=LINE, fg=FG):
        b = tk.Button(parent, text=text, command=cmd, bg=bg, fg=fg, activebackground=bg, activeforeground=fg,
                      relief="flat", bd=0, padx=14, pady=7, font=("Segoe UI", 9, "bold"), cursor="hand2")
        return b

    def _build(self):
        head = tk.Frame(self, bg=BG)
        head.pack(fill="x", padx=16, pady=(14, 10))
        tk.Label(head, image=self._icon, bg=BG).pack(side="left")
        tk.Label(head, text="PhoneLink", bg=BG, fg=FG, font=("Segoe UI", 18, "bold")).pack(side="left", padx=10)
        self.badge = tk.Label(head, text="", bg=CARD, fg=FG, font=("Segoe UI", 9, "bold"), padx=12, pady=6)
        self.badge.pack(side="right")

        c = self.card(self, "Pair a phone")
        row = tk.Frame(c, bg=CARD); row.pack(fill="x")
        self.qr = tk.Label(row, bg=CARD); self.qr.pack(side="left")
        right = tk.Frame(row, bg=CARD); right.pack(side="left", padx=16, fill="x", expand=True)
        tk.Label(right, text="1. Scan the QR code on your phone\n2. Tap Open PhoneLink\n3. Type the code below",
                 bg=CARD, fg=DIM, font=("Segoe UI", 9), justify="left").pack(anchor="w")
        self.code_lbl = tk.Label(right, text="", bg=CARD, fg=FG, font=("Consolas", 30, "bold"))
        self.code_lbl.pack(anchor="w", pady=(10, 0))
        self.exp_lbl = tk.Label(right, text="", bg=CARD, fg=DIM, font=("Segoe UI", 9))
        self.exp_lbl.pack(anchor="w")
        self.url_lbl = tk.Label(c, text="", bg=CARD, fg=DIM, font=("Consolas", 9))
        self.url_lbl.pack(anchor="w", pady=(8, 0))

        p = self.card(self, "Pairing mode")
        r = tk.Frame(p, bg=CARD); r.pack(fill="x")
        self.pair_btn = self.btn(r, "", self._toggle_pair)
        self.pair_btn.pack(side="left")
        self.btn(r, "New code", self._new_code).pack(side="left", padx=8)
        tk.Label(p, text="Only phones paired with a code can connect. Pairing turns itself off after one phone pairs.",
                 bg=CARD, fg=DIM, font=("Segoe UI", 9), wraplength=420, justify="left").pack(anchor="w", pady=(8, 0))

        d = self.card(self, "Devices")
        self.tree = ttk.Treeview(d, columns=("name", "state", "seen"), show="headings", height=5, selectmode="browse")
        for col, txt, w in (("name", "Device", 170), ("state", "Status", 110), ("seen", "Last seen", 120)):
            self.tree.heading(col, text=txt); self.tree.column(col, width=w, anchor="w")
        self.tree.pack(fill="x")
        r = tk.Frame(d, bg=CARD); r.pack(fill="x", pady=(8, 0))
        self.allow_btn = self.btn(r, "Block / Allow", self._toggle_allow); self.allow_btn.pack(side="left")
        self.btn(r, "Remove", self._remove, bg="#3a1b1b", fg="#ffb3b5").pack(side="left", padx=8)

        credit = tk.Frame(self, bg=BG)
        credit.pack(side="bottom", pady=(0, 6))
        tk.Label(credit, text="Steering wheel the application direccio Icon by Icons8 on ", bg=BG, fg="#6b7280",
                 font=("Segoe UI", 6)).pack(side="left")
        link = tk.Label(credit, text="Icon-Icons.com", bg=BG, fg="#7f8da3", font=("Segoe UI", 6, "underline"), cursor="hand2")
        link.pack(side="left")
        link.bind("<Button-1>", lambda e: __import__("webbrowser").open("https://icon-icons.com/authors/10-icons8"))

        s = self.card(self, "System")
        self.ctl_lbl = tk.Label(s, text="", bg=CARD, fg=DIM, font=("Segoe UI", 9), wraplength=430, justify="left")
        self.ctl_lbl.pack(anchor="w")
        self.srv_lbl = tk.Label(s, text="", bg=CARD, fg=DIM, font=("Segoe UI", 9), wraplength=430, justify="left")
        self.srv_lbl.pack(anchor="w", pady=(4, 0))

    # ---------- actions ----------
    def _selected(self):
        sel = self.tree.selection()
        return sel[0] if sel else None

    def _toggle_pair(self):
        self.S.set_pairing(not self.S.pairing)

    def _new_code(self):
        if self.S.pairing:
            self.S.new_code()
        else:
            self.S.set_pairing(True)

    def _toggle_allow(self):
        did = self._selected()
        if not did:
            messagebox.showinfo("PhoneLink", "Select a device first.")
            return
        cur = self.S.devices.get(did, {}).get("allowed", True)
        self.S.set_allowed(did, not cur)

    def _remove(self):
        did = self._selected()
        if did and messagebox.askyesno("Remove device", "Remove this phone? It will need to pair again."):
            self.S.remove(did)

    def _quit(self):
        os._exit(0)

    # ---------- refresh ----------
    def _poll(self):
        S = self.S
        S.refresh_code()
        snap = S.snapshot()
        online = [n for (_, n, a, o, _) in snap if o]

        if S.error:
            kind, txt = RED, f"Server error"
        elif online:
            kind, txt = GREEN, f"Paired · {', '.join(online)} connected"
        elif snap:
            kind, txt = AMBER, "Paired · phone not connected"
        elif S.pairing:
            kind, txt = BLUE, "Waiting for pairing code"
        else:
            kind, txt = RED, "Not paired"
        self.badge.config(text="●  " + txt, fg=kind)

        if S.pairing and S.code:
            self.code_lbl.config(text=f"{S.code[:3]} {S.code[3:]}", fg=FG)
            left = max(0, int(S.code_exp - time.time()))
            self.exp_lbl.config(text=f"Code changes in {left // 60}:{left % 60:02d}")
        else:
            self.code_lbl.config(text="– – –  – – –", fg=LINE)
            self.exp_lbl.config(text="Pairing is off. Turn it on to add a phone.")
        self.pair_btn.config(text="Pairing: ON  (turn off)" if S.pairing else "Pairing: OFF  (turn on)",
                             bg=BLUE if S.pairing else LINE, activebackground=BLUE if S.pairing else LINE)

        sig = tuple(snap)
        if sig != self._dev_sig:
            self._dev_sig = sig
            keep = self._selected()
            self.tree.delete(*self.tree.get_children())
            for did, name, allowed, onl, seen in snap:
                state = "Blocked" if not allowed else ("Connected" if onl else "Offline")
                ago = "now" if onl else time.strftime("%b %d %H:%M", time.localtime(seen))
                self.tree.insert("", "end", iid=did, values=(name, state, ago))
            if keep and self.tree.exists(keep):
                self.tree.selection_set(keep)

        self._tick += 1
        if self._tick % 20 == 1:
            ip = core.local_ip()
            if ip != self.ip or self._qr_img is None:
                self.ip = ip
                self._qr_img = None
            if self._qr_img is None:
                landing = f"http://{self.ip}:{core.HTTP_PORT}/"
                self._qr_img = ImageTk.PhotoImage(make_qr(landing))
                self.qr.config(image=self._qr_img)
                self.url_lbl.config(text=landing)
        if core.pad:
            self.ctl_lbl.config(text="Virtual Xbox controller: ready for BeamNG", fg=GREEN)
        else:
            self.ctl_lbl.config(text=f"Virtual Xbox controller unavailable ({core.PAD_ERR}). Install the ViGEmBus driver and restart. Touchpad and screen still work.", fg=AMBER)
        self.srv_lbl.config(text=(f"Server error: {S.error}" if S.error else
                                  ("Server running · phone page on port 8443" if S.running else "Starting server…")),
                            fg=RED if S.error else DIM)
        self.after(500, self._poll)


if __name__ == "__main__":
    App().mainloop()
