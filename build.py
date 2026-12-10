"""Builds the KiCad plugin package (install with KiCad's Plugin and Content Manager > Install from File).

    python build.py

writes
  ../Website/assets/kicad/quadpcb-kicad-plugin.zip            the download on quadpcb.com/design-tools (always the latest)
  ../Website/assets/kicad/quadpcb-kicad-plugin-<version>.zip  the same file under a name that never changes, for KiCad's
                                                              official repository, which pins each version's checksum
  pcm-submission/packages/com.quadpcb.order/                  metadata.json and icon.png for the merge request to
                                                              gitlab.com/kicad/addons/metadata

A published version's zip must never be rebuilt: change the version number in metadata.json first.
"""
import hashlib
import json
import os
import shutil
import zipfile

HERE = os.path.dirname(os.path.abspath(__file__))
SITE_DIR = os.path.join(HERE, "..", "Website", "assets", "kicad")
SITE_URL = "https://quadpcb.com/assets/kicad/"

meta = json.load(open(os.path.join(HERE, "metadata.json"), encoding="utf-8"))
version = meta["versions"][0]["version"]
latest = os.path.join(SITE_DIR, "quadpcb-kicad-plugin.zip")
fixed_name = "quadpcb-kicad-plugin-%s.zip" % version
fixed = os.path.join(SITE_DIR, fixed_name)

files = [("metadata.json", os.path.join(HERE, "metadata.json"))]
for folder in ("plugins", "resources"):
    for name in sorted(os.listdir(os.path.join(HERE, folder))):
        if name.endswith((".py", ".png")):
            files.append((folder + "/" + name, os.path.join(HERE, folder, name)))

with zipfile.ZipFile(latest, "w", zipfile.ZIP_DEFLATED) as z:
    for arc, path in files:
        z.write(path, arc)
shutil.copyfile(latest, fixed)

data = open(fixed, "rb").read()
entry = dict(meta["versions"][0],
             download_url=SITE_URL + fixed_name,
             download_sha256=hashlib.sha256(data).hexdigest(),
             download_size=len(data),
             install_size=sum(os.path.getsize(p) for _, p in files))

out = os.path.join(HERE, "pcm-submission", "packages", meta["identifier"])
os.makedirs(out, exist_ok=True)
repo_meta_path = os.path.join(out, "metadata.json")
published = json.load(open(repo_meta_path, encoding="utf-8"))["versions"] if os.path.exists(repo_meta_path) else []
versions = [v for v in published if v["version"] != version] + [entry]   # earlier versions stay listed
repo_meta = dict(meta, versions=sorted(versions, key=lambda v: [int(x) for x in v["version"].split(".")], reverse=True))
with open(repo_meta_path, "w", encoding="utf-8", newline="\n") as f:
    f.write(json.dumps(repo_meta, indent=2, ensure_ascii=False) + "\n")
shutil.copyfile(os.path.join(HERE, "resources", "icon.png"), os.path.join(out, "icon.png"))

print("built version", version, "->", os.path.relpath(fixed, HERE), "and quadpcb-kicad-plugin.zip")
print("files:", [a for a, _ in files])
print("repository entry:", os.path.relpath(out, HERE), "sha256", entry["download_sha256"][:16] + "...",
      "size", entry["download_size"], "installed", entry["install_size"])
