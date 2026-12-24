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


def install(z, names, prefix):
    """Unpack over this folder, install the Python packages, then write version.json. That file is what says "newest
    version", so it goes last: an update cut off halfway is simply done again by the next Update.bat. If a step fails,
    the old files are put back and the error goes on to main()."""
    old = {}  # file -> what was in it (None: it's new)
    version = prefix + "hivemind/version.json"
    try:
        for n in sorted(names, key=lambda n: n == version):
            rel = n[len(prefix):]
            if not rel or n.endswith("/") or rel.startswith(KEEP) or ".." in Path(rel).parts:
                continue
            if n == version:
                py = HERE / ".venv" / "Scripts" / "python.exe"
                if py.exists():  # always: quick when everything is there, and it retries one that failed before
                    print("Checking Python packages...")
                    if subprocess.run([str(py), "-m", "pip", "install", "-q", "--disable-pip-version-check", "-r",
                                       str(HERE / "requirements.txt")]).returncode:
                        raise RuntimeError("the Python packages didn't install (see above)")
            data, dest = z.read(n), HERE / rel
            old[dest] = dest.read_bytes() if dest.exists() else None
            dest.parent.mkdir(parents=True, exist_ok=True)
            dest.write_bytes(data)
    except BaseException:  # Ctrl+C too
        print("The update didn't finish. Putting the old files back...")
        for dest, was in old.items():
            try:
                if was is None:
                    dest.unlink(missing_ok=True)
                elif dest.read_bytes() != was:
                    dest.write_bytes(was)
            except OSError as e:
                print(f"Couldn't put back {dest.name}: {e}. Run Update.bat again to repair it.")
        raise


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
    try:
        z = zipfile.ZipFile(io.BytesIO(_get(remote["zip"])))
    except Exception as e:
        print(f"Couldn't download the update: {e}\nNothing was changed. Start Hive Mind with HiveMind.bat.")
        return 1
    names = z.namelist()
    prefix = "HiveMind/" if all(n.startswith("HiveMind/") for n in names) else ""
    if prefix + "main.py" not in names or prefix + "hivemind/version.json" not in names:
        print("That download doesn't look like Hive Mind; nothing was changed.")
        return 1
    try:
        install(z, names, prefix)
    except Exception as e:
        print(f"Not updated: {e}\nYou still have Hive Mind {installed}: start it with HiveMind.bat. "
              "Run Update.bat to try again.")
        return 1
    print(f"Updated to Hive Mind {remote['version']}.")
    if restart:
        print("Starting Hive Mind...")
        # .\ and no full path: cmd breaks a quoted path with ( ) or & in it, like "HiveMind (1)"
        subprocess.Popen(["cmd", "/c", r".\HiveMind.bat"], cwd=str(HERE))
        time.sleep(3)
    else:
        print("Start it with HiveMind.bat.")
    return 0


if __name__ == "__main__":
    code = main()
    if code or "--restart" not in sys.argv:
        input("\nPress Enter to close.")
    sys.exit(code)
