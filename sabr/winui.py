"""Windows front end: the same screens as the terminal app, drawn in a window. Also the microphone helper (--mic)."""
import io, re, sys, time
from math import ceil

from PIL import Image

KEYSYMS = {"Up": "up", "Down": "down", "Left": "left", "Right": "right", "Prior": "pgup", "Next": "pgdn", "Delete": "del",
           "BackSpace": "backspace", "Tab": "tab", "Return": "enter", "KP_Enter": "enter", "Escape": "esc"}
CHARS = {"\r": "enter", "\t": "tab", "\x7f": "backspace", "\x03": "ctrl-c"}
SGR = re.compile(r"\x1b\[([0-9;]*)m")


def mic():
    """Writes raw 16 kHz mono audio to stdout, like parec does on Linux."""
    import sounddevice as sd
    with sd.RawInputStream(samplerate=16000, channels=1, dtype="int16", blocksize=1600) as stream:
        while True:
            data, _ = stream.read(1600)
            sys.stdout.buffer.write(bytes(data)); sys.stdout.buffer.flush()


def hexa(rgb): return "#%02x%02x%02x" % tuple(rgb)


def segments(line, default_fg, default_bg):
    """Splits a line from App.draw (with colour codes) into (text, fg, bg, bold) pieces."""
    fg, bg, bold, out = default_fg, default_bg, False, []
    parts = SGR.split(line)
    for i in range(0, len(parts), 2):
        if parts[i]: out.append((parts[i], fg, bg, bold))
        if i + 1 >= len(parts): break
        codes, j = parts[i + 1].split(";") if parts[i + 1] else ["0"], 0
        while j < len(codes):
            c = codes[j]
            if c in ("38", "48") and codes[j + 1:j + 2] == ["2"]:      # 24-bit colour: 38;2;r;g;b or 48;2;r;g;b
                rgb = tuple(int(x) for x in codes[j + 2:j + 5])
                if c == "38": fg = rgb
                else: bg = rgb
                j += 5
                continue
            if c == "0": fg, bg, bold = default_fg, default_bg, False
            elif c == "1": bold = True
            elif c == "22": bold = False
            j += 1
    return out


def run(app, background):
    """Opens the window and runs the app until its screen asks to quit (Esc on the main list)."""
    import tkinter as tk
    from tkinter import font as tkfont
    from PIL import ImageTk

    fg0, bg0 = (243, 234, 215), background

    root = tk.Tk()
    root.title("Sabr")
    have = tkfont.families()
    family = next((f for f in ("Consolas", "Cascadia Mono", "DejaVu Sans Mono", "Courier New") if f in have), "Courier")
    font = tkfont.Font(family=family, size=13)
    bold = tkfont.Font(family=family, size=13, weight="bold")
    cw, ch = font.measure("M"), font.metrics("linespace")
    root.geometry(f"{100 * cw}x{36 * ch}")
    text = tk.Text(root, font=font, bg=hexa(bg0), fg=hexa(fg0), wrap="none", borderwidth=0, highlightthickness=0,
                   padx=0, pady=0, spacing1=0, spacing2=0, spacing3=0, takefocus=0, state="disabled", insertwidth=0,
                   cursor="arrow")
    text.pack(fill="both", expand=True)
    root.update_idletasks()

    tags, frame, photo = {}, [None], [None]
    ticked = [0.0]
    closed = [False]

    def tag(fg, bg_, is_bold):
        key = (fg, bg_, is_bold)
        if key not in tags:
            name = f"t{len(tags)}"
            text.tag_configure(name, foreground=hexa(fg), background=hexa(bg_), font=bold if is_bold else font)
            tags[key] = name
        return tags[key]

    def add_text(index, line):
        for piece, fg, bg_, is_bold in segments(line, fg0, bg0):
            text.insert(index, piece, tag(fg, bg_, is_bold))

    def paint(lines, png, top):
        text.configure(state="normal")
        text.delete("1.0", "end")
        if frame[0]: frame[0].destroy(); frame[0] = None
        head, tail, span = lines, [], 0
        if png:
            img = Image.open(io.BytesIO(png))
            span = ceil(img.height / ch)
            head, tail = lines[:top], lines[top + span:]
        for n, line in enumerate(head):
            if n: text.insert("end", "\n")
            add_text("end", line)
        if png:
            if head: text.insert("end", "\n")
            photo[0] = ImageTk.PhotoImage(img)
            frame[0] = tk.Frame(text, width=img.width, height=span * ch, bg=hexa(bg0))
            frame[0].pack_propagate(False)
            tk.Label(frame[0], image=photo[0], bd=0, bg=hexa(bg0)).pack(anchor="nw")
            text.window_create("end", window=frame[0])
            text.insert("end", "\n")
        for line in tail:
            add_text("end", line); text.insert("end", "\n")
        text.configure(state="disabled")
        text.yview_moveto(0)

    def window_size():
        return max(1, root.winfo_width() // cw), max(1, root.winfo_height() // ch)

    def draw_frame():
        cols, rows = window_size()
        if cols < 50 or rows < 16:
            text.configure(state="normal"); text.delete("1.0", "end")
            text.insert("end", "Make the window a little bigger.")
            text.configure(state="disabled")
            if frame[0]: frame[0].destroy(); frame[0] = None
            return
        lines, png, top = app.draw(cols, rows, cw, ch)
        paint(lines, png, top)

    def draw_header():
        text.configure(state="normal")
        text.delete("2.0", "2.end")
        add_text("2.0", app.header())
        text.configure(state="disabled")

    def close():
        if closed[0]: return
        closed[0] = True
        with app.lock:
            app.hush(); app.quiet()
            if app.screen == "recite": app.finish()
        root.destroy()

    def on_key(event):
        if closed[0]: return "break"
        k = KEYSYMS.get(event.keysym) or CHARS.get(event.char) or (event.char if len(event.char) == 1 and event.char.isprintable() else None)
        if k is None: return "break"
        try:
            with app.lock: app.key(k)
        except KeyboardInterrupt:
            close()
        return "break"

    def on_resize(event):
        if event.widget is root:
            with app.lock: app.dirty = True

    def tick():
        if closed[0]: return
        try:
            with app.lock:
                if app.dirty:
                    app.dirty = False
                    draw_frame()
                elif app.listener and time.time() - ticked[0] > 0.15:
                    ticked[0] = time.time()
                    if window_size()[0] >= 50 and window_size()[1] >= 16: draw_header()
        finally:
            if not closed[0]: root.after(30, tick)

    root.bind("<KeyPress>", on_key)
    root.bind("<Configure>", on_resize)
    root.protocol("WM_DELETE_WINDOW", close)
    root.focus_force()
    tick()
    root.mainloop()
    if app.note.startswith("Could not save"): print(app.note, file=sys.stderr)


if __name__ == "__main__" and "--mic" in sys.argv:
    mic()
