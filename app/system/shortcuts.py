"""Windows shortcut (.lnk) helpers shared by the app scanner and voice actions."""
from __future__ import annotations


def lnk_target(path: str) -> str:
    """Target of a .lnk shortcut ("" if it cannot be read). Other paths unchanged."""
    if not path.lower().endswith(".lnk"):
        return path
    try:
        import comtypes.client
        from comtypes.persist import IPersistFile
        from comtypes.shelllink import ShellLink

        link = comtypes.client.CreateObject(ShellLink)
        link.QueryInterface(IPersistFile).Load(path, 0)
        return link.GetPath(0) or ""
    except Exception:
        return ""
