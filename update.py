"""Hive Mind updater (run Update.bat). Downloads the newest Hive Mind and unpacks it over this folder.
Your settings folder (settings, profiles, snapshots, Discord) and any patterns you imported are kept:
files are only added or replaced, never deleted. Stdlib only, so it works even if Hive Mind is broken."""
import io
import json
import re
import subprocess
import sys
import time
import urllib.request
import zipfile
from pathlib import Path

HERE = Path(__file__).resolve().parent
VERSION_FILE = HERE / "hivemind" / "version.json"
KEEP = ("settings/", ".venv/")  # never touched, even if a download contained them


def _get(url):
    req = urllib.request.Request(url, headers={"User-Agent": "HiveMind-updater"})
    with urllib.request.urlopen(req, timeout=30) as r:
        return r.read()


def _ver(v):
    return tuple(int(x) for x in str(v).lstrip("v").split(".") if x.isdigit())


def _running():
    """True if a Hive Mind window is open (its files can't be replaced safely while it runs)."""
    import ctypes
    return bool(ctypes.windll.user32.FindWindowW(None, "Hive Mind"))


def check():
    """(installed version, newer manifest or None). Raises if the update address can't be read."""
    local = json.loads(VERSION_FILE.read_text(encoding="utf-8"))
    url = local.get("manifest_url")
    if not url:
        return local["version"], None
    remote = json.loads(_get(url))
    return local["version"], remote if _ver(remote["version"]) > _ver(local["version"]) else None


def changelog(installed, remote):
    """[(version, notes)] for every release newer than `installed`, newest first. Read from the GitHub
    releases list when the update address is on GitHub, else just the manifest's notes."""
    m = re.match(r"https://github\.com/([^/]+/[^/]+)/releases/", remote.get("zip", ""))
    if m:
        try:
            rel = json.loads(_get(f"https://api.github.com/repos/{m.group(1)}/releases?per_page=30"))
            out = [(r["tag_name"].lstrip("v"), (r.get("body") or "").strip()) for r in rel
                   if not r.get("draft") and _ver(r["tag_name"]) > _ver(installed)]
            if out:
                return out
        except Exception:
            pass
    return [(remote["version"], remote.get("notes", ""))]


def main():
    restart = "--restart" in sys.argv  # started from Hive Mind's update popup: start it again afterwards
    try:
        installed, remote = check()
    except Exception as e:
        print(f"Couldn't check for updates: {e}")
        return 1
    print(f"Installed: Hive Mind {installed}")
    if not json.loads(VERSION_FILE.read_text(encoding="utf-8")).get("manifest_url"):
        print("No update address is set in hivemind/version.json.")
        return 1
    if not remote:
        print("You already have the newest version.")
        return 0
    print(f"New version {remote['version']}: {remote.get('notes', '')}")
    for _ in range(30):  # Hive Mind closes itself after starting us from its popup
        if not _running():
            break
        time.sleep(0.5)
    else:
        print("Close Hive Mind first, then run Update.bat again.")
        return 1
    print("Downloading...")
    data = _get(remote["zip"])
    z = zipfile.ZipFile(io.BytesIO(data))
    names = z.namelist()
    prefix = "HiveMind/" if all(n.startswith("HiveMind/") for n in names) else ""
    if prefix + "main.py" not in names or prefix + "hivemind/version.json" not in names:
        print("That download doesn't look like Hive Mind; nothing was changed.")
        return 1
    old_req = (HERE / "requirements.txt").read_bytes() if (HERE / "requirements.txt").exists() else b""
    for n in names:
        rel = n[len(prefix):]
        if not rel or n.endswith("/") or rel.startswith(KEEP) or ".." in Path(rel).parts:
            continue
        dest = HERE / rel
        dest.parent.mkdir(parents=True, exist_ok=True)
        dest.write_bytes(z.read(n))
    new_req = (HERE / "requirements.txt").read_bytes()
    py = HERE / ".venv" / "Scripts" / "python.exe"
    if new_req != old_req and py.exists():
        print("Updating Python packages...")
        subprocess.run([str(py), "-m", "pip", "install", "-q", "-r", str(HERE / "requirements.txt")])
    print(f"Updated to Hive Mind {remote['version']}.")
    if restart:
        print("Starting Hive Mind...")
        subprocess.Popen(["cmd", "/c", str(HERE / "HiveMind.bat")], cwd=str(HERE))
        time.sleep(3)
    else:
        print("Start it with HiveMind.bat.")
    return 0


if __name__ == "__main__":
    code = main()
    if code or "--restart" not in sys.argv:
        input("\nPress Enter to close.")
    sys.exit(code)
