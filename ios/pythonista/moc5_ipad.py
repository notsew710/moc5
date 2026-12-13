# MOC5 on iPad via Pythonista 3 (no Mac needed).  Engine only, no website.
#
# Setup (once):
#   1. Install Pythonista 3 from the App Store.
#   2. In Pythonista, make a folder "moc5" and put these files in it (Files app > share > Pythonista,
#      or the "+" > Import in Pythonista): moc5_ipad.py (this file), moc5_rc.py, moc5_volume.py, moc5_tab.py.
#   3. Open moc5_ipad.py and press play.
#
# Notes: Pythonista cannot compile C, so this runs the pure-Python engine.  That is correct but slow
# (roughly 0.003-0.3 MB/s depending on effort).  Use "Fast" for big files; "Best" for small ones.
# Files made here are normal .moc5 files; the Python tool and the iPad C library read them too
# (the C library cannot read "Fast" files from LZMA mode yet).
import os
import sys
import time

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
os.environ["MOC5_NO_C"] = "1"      # no compiler on iOS
os.environ["MOC5_JOBS"] = "1"      # no worker processes on iOS

import console          # Pythonista modules
import dialogs

import moc5_rc          # noqa: E402

OUT = os.path.join(os.path.expanduser("~/Documents"), "moc5_out")
os.makedirs(OUT, exist_ok=True)


def main():
    action = dialogs.alert("MOC5", "What do you want to do?", "Compress", "Restore a .moc5")
    path = dialogs.pick_document()
    if not path:
        return
    with open(path, "rb") as f:
        data = f.read()
    name = os.path.basename(path)
    t0 = time.time()
    if action == 1:
        effort = ["fast", "balanced", "best"][
            dialogs.alert("Effort", "Fast is quickest; Best is smallest and can take minutes.",
                          "Fast", "Balanced", "Best") - 1]
        console.show_activity("Compressing %s (%d bytes, %s)..." % (name, len(data), effort))
        try:
            blob = moc5_rc.ship_best(data, effort=effort)[0]
        finally:
            console.hide_activity()
        dest = os.path.join(OUT, name + ".moc5")
        result = blob
        msg = "%d -> %d bytes (%.1f%%)" % (len(data), len(blob), 100.0 * len(blob) / max(1, len(data)))
    else:
        console.show_activity("Restoring %s..." % name)
        try:
            result = moc5_rc.decompress_lz(data)
        finally:
            console.hide_activity()
        base = name[:-5] if name.endswith(".moc5") else name + ".restored"
        dest = os.path.join(OUT, base)
        msg = "%d -> %d bytes" % (len(data), len(result))
    tmp = dest + ".partial"
    with open(tmp, "wb") as f:       # write whole, then rename: never leaves a half file
        f.write(result)
    os.replace(tmp, dest)
    console.hud_alert("Done in %.1fs" % (time.time() - t0))
    print(msg)
    print("Saved:", dest)
    console.open_in(dest)            # share sheet: Save to Files, AirDrop, etc.


main()
