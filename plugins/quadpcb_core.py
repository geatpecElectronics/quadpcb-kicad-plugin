"""
QuadPCB order: turns a KiCad board into a QuadPCB order package and uploads it.

The package is a .zip with
  - Gerbers for every copper layer, solder mask, silkscreen, paste (only sides with SMD pads) and the board outline
  - Excellon drill files (plated and non-plated holes separately), in mm
  - assembly/<board>-BOM.csv and assembly/<board>-CPL.csv, when the board has parts and assembly is wanted
  - quadpcb.json: the part, joint and BOM line counts, so the quote page can fill in the assembly details

The user's board is never changed: the current board (unsaved edits included) is saved to a temporary copy, its copper
pours are refilled there, and everything is exported from that copy with kicad-cli.

Used by the action plugin (__init__.py). Also runs without the KiCad window, with KiCad's own Python:
    python quadpcb_core.py myboard.kicad_pcb [--no-assembly] [--upload]
Set QUADPCB_SITE to send uploads somewhere other than https://quadpcb.com (for testing).
"""
import csv
import io
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import urllib.error
import urllib.parse
import urllib.request
import zipfile

import pcbnew

VERSION = "1.0.2"
SITE = os.environ.get("QUADPCB_SITE", "https://quadpcb.com").rstrip("/")
NM = 1e6
MPN_FIELDS = ["mpn", "manufacturer part number", "manufacturer_part_number", "mfr part number", "mfr. no", "mfr no",
              "part number", "partnumber", "pn"]
LCSC_FIELDS = ["lcsc", "lcsc part", "lcsc part #", "lcsc#", "jlcpcb part #"]
MAKER_FIELDS = ["manufacturer", "mfr", "mfr.", "manufacturer name"]


def log(msg):
    if os.environ.get("QUADPCB_DEBUG"):
        import time
        sys.stderr.write("%.1f %s\n" % (time.time() % 1000, msg))
        sys.stderr.flush()


class OrderError(Exception):
    """A problem to show to the user as it is."""


# ---------- KiCad ----------
def find_cli():
    """kicad-cli sits next to the KiCad programs (Windows, Linux) or in the app bundle (macOS)."""
    names = ["kicad-cli.exe", "kicad-cli"]
    dirs = [os.path.dirname(sys.executable)]
    p = os.path.abspath(sys.executable)
    while True:
        parent = os.path.dirname(p)
        if parent == p:
            break
        p = parent
        if os.path.basename(p) == "Contents":
            dirs.append(os.path.join(p, "MacOS"))
        dirs.append(os.path.join(p, "bin"))
    dirs += ["/Applications/KiCad/KiCad.app/Contents/MacOS", "/usr/bin", "/usr/local/bin"]
    for d in dirs:
        for n in names:
            f = os.path.join(d, n)
            if os.path.isfile(f):
                return f
    found = shutil.which("kicad-cli")
    if found:
        return found
    raise OrderError("Could not find kicad-cli, which comes with KiCad 7 or newer. Please update KiCad.")


def run_cli(cli, args):
    flags = 0x08000000 if sys.platform == "win32" else 0      # CREATE_NO_WINDOW: no console flashing up on Windows
    r = subprocess.run([cli] + args, capture_output=True, text=True, creationflags=flags)
    if r.returncode != 0:
        raise OrderError("KiCad could not export the files:\n" + (r.stderr or r.stdout or "").strip()[-600:])


def attr(fp, flag, method):
    """Footprint flags moved from bit flags to methods between KiCad versions: try both."""
    if hasattr(fp, method):
        try:
            return bool(getattr(fp, method)())
        except Exception:
            pass
    return bool(fp.GetAttributes() & getattr(pcbnew, flag, 0)) if hasattr(pcbnew, flag) else False


def fields(fp):
    out = {}
    try:
        for f in fp.GetFields():
            out[f.GetName().strip().lower()] = f.GetText().strip()
    except Exception:
        pass
    try:                                                         # KiCad 7 keeps extra fields as properties
        props = fp.GetProperties()
        for k in props.keys():
            out.setdefault(str(k).strip().lower(), str(props[k]).strip())
    except Exception:
        pass
    return out


def first(d, keys):
    for k in keys:
        if d.get(k) and d[k] != "~":
            return d[k]
    return ""


def natural(ref):
    m = re.match(r"([A-Za-z_#]*)(\d*)", ref)
    return (m.group(1), int(m.group(2)) if m.group(2) else 0, ref)


# ---------- parts ----------
def parts(board):
    """Footprints that get assembled: marked SMD or through-hole, not 'do not populate'."""
    out = []
    for fp in board.GetFootprints():
        smd, tht = attr(fp, "FP_SMD", "IsSMD"), attr(fp, "FP_THROUGH_HOLE", "IsThroughHole")
        if not (smd or tht) or attr(fp, "FP_DNP", "IsDNP"):
            continue
        f = fields(fp)
        pos = fp.GetPosition()
        smd_pads = tht_pins = 0
        for pad in fp.Pads():
            a = pad.GetAttribute()
            if a == pcbnew.PAD_ATTRIB_SMD:
                smd_pads += 1
            elif a == pcbnew.PAD_ATTRIB_PTH:
                tht_pins += 1
        try:
            footprint = str(fp.GetFPID().GetLibItemName())
        except Exception:
            footprint = ""
        out.append({
            "ref": fp.GetReference(), "value": fp.GetValue(), "footprint": footprint,
            "mpn": first(f, MPN_FIELDS), "maker": first(f, MAKER_FIELDS), "lcsc": first(f, LCSC_FIELDS),
            "type": "SMD" if smd else "THT",
            "bottom": fp.GetLayer() == pcbnew.B_Cu,
            "x": pos.x / NM, "y": -pos.y / NM,                   # Y up, the same coordinates as the Gerbers
            "rot": fp.GetOrientationDegrees() % 360,
            "in_bom": not attr(fp, "FP_EXCLUDE_FROM_BOM", "IsExcludedFromBOM"),
            "in_cpl": not attr(fp, "FP_EXCLUDE_FROM_POS_FILES", "IsExcludedFromPosFiles"),
            "smd_pads": smd_pads if smd else 0, "tht_pins": tht_pins,
        })
    return out


def bom_csv(items):
    groups = {}
    for p in items:
        if p["in_bom"]:
            groups.setdefault((p["value"], p["footprint"], p["maker"], p["mpn"], p["lcsc"], p["type"]), []).append(p["ref"])
    rows = sorted(groups.items(), key=lambda kv: natural(sorted(kv[1], key=natural)[0]))
    s = io.StringIO()
    w = csv.writer(s, lineterminator="\r\n")
    w.writerow(["Designator", "Quantity", "Value", "Footprint", "Manufacturer", "MPN", "LCSC", "Type"])
    for (value, footprint, maker, mpn, lcsc, kind), refs in rows:
        refs.sort(key=natural)
        w.writerow([",".join(refs), len(refs), value, footprint, maker, mpn, lcsc, kind])
    return s.getvalue(), len(rows)


def cpl_csv(items):
    s = io.StringIO()
    w = csv.writer(s, lineterminator="\r\n")
    w.writerow(["Designator", "Mid X", "Mid Y", "Layer", "Rotation", "Type"])
    for p in sorted((p for p in items if p["in_cpl"]), key=lambda p: natural(p["ref"])):
        w.writerow([p["ref"], "%.4fmm" % p["x"], "%.4fmm" % p["y"], "Bottom" if p["bottom"] else "Top", "%g" % round(p["rot"], 3), p["type"]])
    return s.getvalue()


# ---------- package ----------
def summary(board, assembly=True, items=None):
    """Layer count, size and assembly counts: what the quote page and the price check need."""
    items = parts(board) if items is None else items
    asm = None
    if assembly and items:
        _, lines = bom_csv(items)
        sides = "both" if any(p["bottom"] for p in items) and any(not p["bottom"] for p in items) else ("bottom" if items[0]["bottom"] else "top")
        asm = {"parts": len(items), "bomLines": lines, "sides": sides,
               "smdJoints": sum(p["smd_pads"] for p in items), "thtPins": sum(p["tht_pins"] for p in items)}
    box = board.GetBoardEdgesBoundingBox()
    return {"layers": board.GetCopperLayerCount(), "size": [round(box.GetWidth() / NM, 2), round(box.GetHeight() / NM, 2)], "assembly": asm}


def price(info, qty):
    """The price QuadPCB would quote for this board in standard options, GST included. Raises OrderError if offline."""
    a = info.get("assembly")
    body = {"layers": info["layers"], "w": info["size"][0], "h": info["size"][1], "qty": qty}
    if a:
        body["assembly"] = {"on": True, "qty": qty, "sides": 2 if a["sides"] == "both" else 1,
                            "joints": a["smdJoints"], "bomLines": a["bomLines"], "thtPins": a["thtPins"]}
    req = urllib.request.Request(SITE + "/api/price", data=json.dumps(body).encode("utf-8"), method="POST",
                                 headers={"Content-Type": "application/json", "User-Agent": "QuadPCB-KiCad/" + VERSION})
    try:
        ctx = _context() if SITE.startswith("https:") else None
        with urllib.request.urlopen(req, timeout=15, context=ctx) as r:
            d = json.loads(r.read().decode("utf-8"))
        return {"total": float(d["total"]), "perBoard": float(d["perBoard"])}
    except Exception as e:
        raise OrderError("Price not available right now (%s)" % getattr(e, "reason", e))


QTY_STEPS = [5, 10, 15, 20, 25, 30, 50, 75, 100, 150, 200, 250, 300, 500, 750, 1000]


def build(board, assembly=True, out_zip=None):
    """Exports the board. Returns (zip path, details shown to the user and sent as quadpcb.json)."""
    src = board.GetFileName()
    if not src:
        raise OrderError("Save the board first, then click Order from QuadPCB again.")
    name = os.path.splitext(os.path.basename(src))[0]
    safe = re.sub(r"[^\w.-]+", "_", name).strip("._") or "board"
    cli = find_cli()
    work = tempfile.mkdtemp(prefix="quadpcb-")
    quiet = None
    try:
        import wx
        quiet = wx.LogNull()      # KiCad's warnings about the copy (a missing font, say) would pop up and wait for a click
    except Exception:
        pass
    try:
        copy = os.path.join(work, safe + ".kicad_pcb")
        log("save copy"); pcbnew.SaveBoard(copy, board)
        log("load copy"); b = pcbnew.LoadBoard(copy)
        try:
            log("fill zones"); pcbnew.ZONE_FILLER(b).Fill(b.Zones())
            log("save filled"); pcbnew.SaveBoard(copy, b)
        except Exception:
            pass                                                 # pours stay as they were last filled

        n = b.GetCopperLayerCount()
        copper = ["F.Cu"] + ["In%d.Cu" % i for i in range(1, n - 1)] + (["B.Cu"] if n > 1 else [])
        items = parts(b)
        smd_top = any(p["type"] == "SMD" and not p["bottom"] for p in items)
        smd_bot = any(p["type"] == "SMD" and p["bottom"] for p in items)
        layers = copper + ["F.Mask", "B.Mask", "F.Silkscreen", "B.Silkscreen", "Edge.Cuts"]
        layers += (["F.Paste"] if smd_top else []) + (["B.Paste"] if smd_bot else [])
        gdir = os.path.join(work, "out") + os.sep
        os.makedirs(gdir)
        log("gerbers"); run_cli(cli, ["pcb", "export", "gerbers", "--output", gdir, "--layers", ",".join(layers), copy])
        run_cli(cli, ["pcb", "export", "drill", "--output", gdir, "--format", "excellon", "--drill-origin", "absolute",
                      "--excellon-units", "mm", "--excellon-separate-th", copy])

        files = sorted(f for f in os.listdir(gdir) if os.path.isfile(os.path.join(gdir, f)))
        if not any(re.search(r"\.(gtl|gbl)$", f, re.I) for f in files):          # Protel names: copper is .gtl / .gbl
            raise OrderError("KiCad exported no copper layers. Check that the board has copper and try again.")

        bom = cpl = None
        if assembly and items:
            bom, _ = bom_csv(items)
            cpl = cpl_csv(items)
        meta = dict(summary(b, assembly, items), source="kicad", plugin=VERSION, kicad=pcbnew.GetBuildVersion(), board=name)

        out_zip = out_zip or os.path.join(tempfile.mkdtemp(prefix="quadpcb-zip-"), safe + "-quadpcb.zip")
        with zipfile.ZipFile(out_zip, "w", zipfile.ZIP_DEFLATED) as z:
            for f in files:
                z.write(os.path.join(gdir, f), f)
            if asm:
                z.writestr("assembly/%s-BOM.csv" % safe, "﻿" + bom)      # BOM mark so Excel reads the text as UTF-8
                z.writestr("assembly/%s-CPL.csv" % safe, "﻿" + cpl)
            z.writestr("quadpcb.json", json.dumps(meta, indent=2))
        return out_zip, meta
    finally:
        del quiet
        shutil.rmtree(work, ignore_errors=True)


def save_copy(zip_path, board):
    """A copy next to the board (in a 'quadpcb' folder), so the files are at hand if the upload doesn't go through."""
    d = os.path.join(os.path.dirname(board.GetFileName()), "quadpcb")
    os.makedirs(d, exist_ok=True)
    dest = os.path.join(d, os.path.basename(zip_path))
    shutil.copyfile(zip_path, dest)
    return dest


# ---------- upload ----------
def _context():
    import ssl
    try:
        import certifi
        return ssl.create_default_context(cafile=certifi.where())
    except Exception:
        return ssl.create_default_context()


def upload(zip_path, name, qty=None):
    """Sends the package to QuadPCB. Returns the address of the quote page for it."""
    with open(zip_path, "rb") as f:
        data = f.read()
    req = urllib.request.Request(SITE + "/api/gerbers?name=" + urllib.parse.quote(name), data=data, method="POST",
                                 headers={"Content-Type": "application/octet-stream", "User-Agent": "QuadPCB-KiCad/" + VERSION})
    try:
        ctx = _context() if SITE.startswith("https:") else None
        with urllib.request.urlopen(req, timeout=120, context=ctx) as r:
            d = json.loads(r.read().decode("utf-8"))
    except urllib.error.HTTPError as e:
        try:
            msg = json.loads(e.read().decode("utf-8")).get("error")
        except Exception:
            msg = None
        raise OrderError("QuadPCB did not accept the upload: " + (msg or "error %d" % e.code))
    except (urllib.error.URLError, OSError) as e:
        raise OrderError("Could not reach quadpcb.com. Check your internet connection. (%s)" % getattr(e, "reason", e))
    if not re.fullmatch(r"[a-f0-9]{32}", str(d.get("id", ""))):
        raise OrderError("QuadPCB sent an unexpected reply. Please try again.")
    return SITE + "/quote?kicad=" + d["id"] + ("&qty=%d" % qty if qty else "")


if __name__ == "__main__":
    args = [a for a in sys.argv[1:] if not a.startswith("--")]
    if not args:
        sys.exit(__doc__)
    try:
        import wx
        _quiet = wx.LogNull()
    except Exception:
        pass
    brd = pcbnew.LoadBoard(args[0])
    try:
        path, info = build(brd, assembly="--no-assembly" not in sys.argv,
                           out_zip=os.path.abspath(args[1]) if len(args) > 1 else None)
        print(json.dumps(info, indent=2))
        print("package:", path)
        if "--price" in sys.argv:
            print("price for 5:", price(info, 5))
        if "--upload" in sys.argv:
            print("quote:", upload(path, os.path.basename(path)))
    except OrderError as e:
        sys.exit("error: %s" % e)
