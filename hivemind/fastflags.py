"""Settings > FastFlags: Roblox's own client flags for less lag (owner, 2026-12-30), in ClientSettings/ClientAppSettings.json
beside the RobloxPlayerBeta.exe that joining opens. Roblox reads that file when it starts, and ignores flags that aren't on its
list (devforum 3966569). Your own flags in that file stay, and come back when it's turned off. A Roblox update makes a new folder:
reconnect.rejoin() calls again() before every join."""
import json
import re
import winreg
from pathlib import Path

from .scan import SETTINGS

FILE = SETTINGS / "fastflags.json"  # {"which": "" | "all" | "pick", "was": {file: your own values of these flags, None: no file}}
ALL = {
    "DFIntDebugFRMQualityLevelOverride": "1",
    "DFFlagDebugPauseVoxelizer": "True",
    "DFFlagTextureQualityOverrideEnabled": "True",
    "DFIntTextureQualityOverride": "0",
    "FIntDebugForceMSAASamples": "0",
    "FIntFRMMaxGrassDistance": "0",
    "FIntFRMMinGrassDistance": "0",
    "FIntGrassMovementReducedMotionFactor": "0",
    "DFIntCSGLevelOfDetailSwitchingDistance": "0",
    "DFIntCSGLevelOfDetailSwitchingDistanceL12": "0",
    "DFIntCSGLevelOfDetailSwitchingDistanceL23": "0",
    "DFIntCSGLevelOfDetailSwitchingDistanceL34": "0",
    "FFlagDebugSkyGray": "True",
    "FFlagDebugGraphicsPreferD3D11": "True",
    "DFFlagDisableDPIScale": "False",
    "FFlagHandleAltEnterFullscreenManually": "False",
    "DFIntConnectionMTUSize": "900",  # (not on Roblox's list: it ignores this one)
}
_NOT = ("Grass", "SkyGray", "DPIScale", "AltEnter", "MTU")
PICK = {k: v for k, v in ALL.items() if not any(n in k for n in _NOT)} | {"FIntDebugForceMSAASamples": "1"}
SETS = {"all": ALL, "pick": PICK}


def read():
    try:
        d = json.loads(FILE.read_text(encoding="utf-8"))
        return {"which": d["which"] if d["which"] in SETS else "", "was": dict(d["was"])}
    except (OSError, ValueError, KeyError, TypeError):
        return {"which": "", "was": {}}


def files():
    """The ClientAppSettings.json of every Roblox that a join can open: the app's and the website's link."""
    out = []
    for scheme in ("roblox", "roblox-player"):
        try:
            with winreg.OpenKey(winreg.HKEY_CLASSES_ROOT, rf"{scheme}\shell\open\command") as k:
                exe = re.match(r'"([^"]+)"|(\S+)', winreg.QueryValueEx(k, "")[0])
        except OSError:
            continue
        exe = Path(exe[1] or exe[2]) if exe else None
        if not exe or not exe.exists():
            continue
        # Bloxstrap and Fishstrap copy their Modifications folder into Roblox's at every start
        home = exe.parent / "Modifications" if (exe.parent / "Modifications").is_dir() else exe.parent
        f = home / "ClientSettings" / "ClientAppSettings.json"
        if f not in out:
            out.append(f)
    return out


def _load(f):
    """Its flags, or None without a file. ValueError: not something to write over."""
    try:
        text = f.read_text(encoding="utf-8-sig")
    except FileNotFoundError:
        return None
    d = json.loads(text) if text.strip() else {}
    if not isinstance(d, dict):
        raise ValueError(f"{f} isn't a list of flags")
    return d


def _save(f, flags):
    f.parent.mkdir(exist_ok=True)
    f.write_text(json.dumps(flags, indent=2), encoding="utf-8")


def _undo(st):
    """Your own values back in every file."""
    for name, was in list(st["was"].items()):
        f = Path(name)
        now = _load(f)
        if now is not None:  # (None: an old version's folder that Roblox deleted)
            now = {k: v for k, v in now.items() if k not in ALL} | (was or {})
            if now or was is not None:
                _save(f, now)
            else:
                f.unlink()
                if not any(f.parent.iterdir()):
                    f.parent.rmdir()
        del st["was"][name]


def use(which):
    """Turn a set on ("all", "pick") or everything off (""). Returns the files it's in now. Roblox has to start again after it."""
    st = read()
    try:
        _undo(st)
        st["which"] = ""
        if which:
            found = files()
            if not found:
                raise OSError("Couldn't find Roblox on this PC")
            for f in found:
                now = _load(f)
                st["was"][str(f)] = None if now is None else {k: v for k, v in now.items() if k in ALL}
                FILE.write_text(json.dumps(st), encoding="utf-8")  # what was yours is noted before it's changed
                _save(f, (now or {}) | SETS[which])
            st["which"] = which
        return list(st["was"])
    finally:
        FILE.write_text(json.dumps(st), encoding="utf-8")


def again(ctl):
    """Before a join: a Roblox update made a new folder without them. Never in the way of the join."""
    st = read()
    try:
        if st["which"] and any(not SETS[st["which"]].items() <= (_load(f) or {}).items() for f in files()):
            use(st["which"])
            ctl.log("FastFlags: Roblox was updated, so they're in its new folder now", "info")
    except (OSError, ValueError) as e:
        ctl.log(f"FastFlags: {e}", "warn")
