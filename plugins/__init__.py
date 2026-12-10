"""
QuadPCB order: a button in KiCad's PCB editor (KiCad 7 or newer) that exports the board's Gerber, drill, BOM and
pick-and-place files, uploads them to QuadPCB and opens an instant quote in the browser. The work is in quadpcb_core.py.
"""
import os
import threading
import webbrowser

import pcbnew
import wx

from . import quadpcb_core as core

HERE = os.path.dirname(os.path.abspath(__file__))


def editor_window():
    for w in wx.GetTopLevelWindows():
        if "pcb editor" in w.GetTitle().lower():
            return w
    return None


def money(v):
    """Indian grouping, as on the quote page: 1,23,456"""
    whole, frac = ("%.2f" % v).split(".")
    head, tail = whole[:-3], whole[-3:]
    while len(head) > 2:
        tail = head[-2:] + "," + tail
        head = head[:-2]
    out = (head + "," + tail) if head else tail
    return out if frac == "00" else out + "." + frac


class OrderDialog(wx.Dialog):
    def __init__(self, parent, board):
        super().__init__(parent, title="Order from QuadPCB")
        self.board = board
        n = len(core.parts(board))                               # the same parts the export puts in the BOM (no DNP)
        name = os.path.basename(board.GetFileName()) or "This board"

        box = wx.BoxSizer(wx.VERTICAL)
        head = wx.StaticText(self, label="Get an instant quote for %s" % name)
        f = head.GetFont()
        f.SetWeight(wx.FONTWEIGHT_BOLD)
        f.SetPointSize(f.GetPointSize() + 1)
        head.SetFont(f)
        box.Add(head, 0, wx.ALL, 14)
        text = wx.StaticText(self, label=(
            "This exports the Gerber and drill files from the board as it is now (unsaved changes included), "
            "uploads them to QuadPCB and opens the quote page in your browser. Your board file is not changed."))
        text.Wrap(420)
        box.Add(text, 0, wx.LEFT | wx.RIGHT | wx.BOTTOM, 14)

        self.asm = wx.CheckBox(self, label="Include BOM and pick-and-place files for assembly (%d parts)" % n)
        self.asm.SetValue(n > 0)
        self.asm.Enable(n > 0)
        box.Add(self.asm, 0, wx.LEFT | wx.RIGHT | wx.BOTTOM, 14)

        qrow = wx.BoxSizer(wx.HORIZONTAL)
        qrow.Add(wx.StaticText(self, label="Quantity"), 0, wx.ALIGN_CENTER_VERTICAL | wx.RIGHT, 8)
        self.qty = wx.Choice(self, choices=[str(q) for q in core.QTY_STEPS])
        self.qty.SetSelection(0)
        qrow.Add(self.qty, 0, wx.RIGHT, 14)
        self.price = wx.StaticText(self, label="")
        pf = self.price.GetFont()
        pf.SetWeight(wx.FONTWEIGHT_BOLD)
        self.price.SetFont(pf)
        qrow.Add(self.price, 1, wx.ALIGN_CENTER_VERTICAL)
        box.Add(qrow, 0, wx.EXPAND | wx.LEFT | wx.RIGHT, 14)
        self.price_note = wx.StaticText(self, label="Standard options, GST included. Change finish, colour and more on the quote page.")
        self.price_note.SetForegroundColour(wx.Colour(100, 110, 120))
        box.Add(self.price_note, 0, wx.ALL, 14)
        note = wx.StaticText(self, label="A copy of the zip is also saved in a 'quadpcb' folder next to your board.")
        note.SetForegroundColour(wx.Colour(100, 110, 120))
        box.Add(note, 0, wx.LEFT | wx.RIGHT | wx.BOTTOM, 14)

        row = wx.BoxSizer(wx.HORIZONTAL)
        self.zip_only = wx.Button(self, label="Save zip only")
        go = wx.Button(self, wx.ID_OK, label="Get instant quote")
        go.SetDefault()
        row.Add(self.zip_only, 0, wx.RIGHT, 8)
        row.AddStretchSpacer()
        row.Add(wx.Button(self, wx.ID_CANCEL, label="Cancel"), 0, wx.RIGHT, 8)
        row.Add(go, 0)
        box.Add(row, 0, wx.EXPAND | wx.ALL, 14)
        self.SetSizerAndFit(box)
        self.CentreOnParent()

        self.upload = True
        self.zip_only.Bind(wx.EVT_BUTTON, self.on_zip_only)
        self.qty.Bind(wx.EVT_CHOICE, lambda _: self.refresh())
        self.asm.Bind(wx.EVT_CHECKBOX, lambda _: self.refresh())
        self.Bind(wx.EVT_WINDOW_DESTROY, self.on_destroy)
        self.alive = True
        self.asked = 0
        self.info = {}
        try:
            self.info[True] = core.summary(board, True)
            self.info[False] = dict(self.info[True], assembly=None)
        except Exception:
            self.info = None
        self.refresh()

    def quantity(self):
        return core.QTY_STEPS[max(0, self.qty.GetSelection())]

    def refresh(self):
        """Asks QuadPCB for the price in the background, so the dialog never freezes; only the latest answer is shown."""
        if not self.info:
            self.price.SetLabel("")
            return
        self.asked += 1
        ask, qty, info = self.asked, self.quantity(), self.info[self.asm.GetValue()]
        self.price.SetLabel("Checking the price...")

        def work():
            try:
                p = core.price(info, qty)
                text = "₹%s for %d boards (₹%s a board)" % (money(p["total"]), qty, money(round(p["total"] / qty, 2)))
            except core.OrderError:
                text = "Price not available offline: you will see it on the quote page"
            wx.CallAfter(self.show_price, ask, text)
        threading.Thread(target=work, daemon=True).start()

    def show_price(self, ask, text):
        if self.alive and ask == self.asked:
            self.price.SetLabel(text)
            self.Layout()

    def on_destroy(self, e):
        if e.GetEventObject() is self:
            self.alive = False
        e.Skip()

    def on_zip_only(self, _):
        self.upload = False
        self.EndModal(wx.ID_OK)


class QuadPCBOrder(pcbnew.ActionPlugin):
    def defaults(self):
        self.name = "Order from QuadPCB"
        self.category = "Manufacturing"
        self.description = "Export Gerber, drill, BOM and pick-and-place files and get an instant QuadPCB quote"
        self.show_toolbar_button = True
        self.icon_file_name = os.path.join(HERE, "icon.png")
        self.dark_icon_file_name = os.path.join(HERE, "icon.png")

    def Run(self):
        board = pcbnew.GetBoard()
        parent = editor_window()
        if not board.GetFileName():
            wx.MessageBox("Save the board first, then click Order from QuadPCB again.", "Order from QuadPCB", wx.ICON_INFORMATION, parent)
            return
        dlg = OrderDialog(parent, board)
        ok = dlg.ShowModal() == wx.ID_OK
        assembly, upload, qty = dlg.asm.GetValue(), dlg.upload, dlg.quantity()
        dlg.Destroy()
        if not ok:
            return

        saved = None
        try:
            busy = wx.BusyInfo("Exporting the files for QuadPCB...", parent)
            try:
                path, _ = core.build(board, assembly=assembly)
                saved = core.save_copy(path, board)
                if upload:
                    wx.Yield()
                    url = core.upload(path, os.path.basename(path), qty)
            finally:
                del busy
        except core.OrderError as e:
            extra = "\n\nThe files were saved here, so you can upload them on quadpcb.com/quote:\n%s" % saved if saved else ""
            wx.MessageBox(str(e) + extra, "Order from QuadPCB", wx.ICON_WARNING, parent)
            return
        except Exception as e:                                   # anything unexpected: say what, never crash the editor
            wx.MessageBox("Something went wrong while exporting: %s" % e, "Order from QuadPCB", wx.ICON_ERROR, parent)
            return

        if upload:
            webbrowser.open(url)
        else:
            wx.MessageBox("The zip is saved here:\n%s\n\nUpload it on quadpcb.com/quote when you are ready." % saved,
                          "Order from QuadPCB", wx.ICON_INFORMATION, parent)


QuadPCBOrder().register()
