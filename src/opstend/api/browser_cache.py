"""What the browser's own HTTP cache may hold of the API: nothing. That cache is on disk and
does not end with the session, unlike the offline copy of the service worker.

The web app asks with `cache: "no-store"`. The server says the same for whatever else reads
an address: links, downloads, other programs. The addresses of the offline copy are left
without it, because the service worker stores no answer that says `no-store`.
"""

import re

from fastapi import Request, Response

# The same list as `KEPT` in `web/public/sw.js`; `tests/test_offline_list.py` holds them equal.
OFFLINE = [
    r"^\/api\/i18n(\/[^/?]+)?$",
    r"^\/api\/(overview|hosts|guests|services|network|security|jobs|workloads|updates)$",
    r"^\/api\/(app-updates|catalog|catalog-template|publications|public-entry|vpn|policy|cluster)$",
    r"^\/api\/(first-steps|island|system-services|relocation|proxmox|vulnerability-data|web-apps)$",
    r"^\/api\/(kept-data|model-service|model-table|adoptable-guests|onboarding|disaster)$",
    r"^\/api\/(apps\/overview|apps\/update-default|zorec\/status|jobs\/waiting|cluster\/ca)$",
    r"^\/api\/(publications\/targets|publications\/sign-in-groups|public-entry\/routes)$",
    r"^\/api\/(disaster\/inventory|disaster\/drills|onboarding\/vpn-plan)$",
    r"^\/api\/(network\/modules|network\/sources|network\/source-types)$",
    r"^\/api\/(proxmox\/firewall-outcomes|proxmox\/firewall-waiting|proxmox\/firewall\/[^/?]+)$",
    r"^\/api\/proxmox\/guests\/[^?]+\/ha$",
    r"^\/api\/(web-certificate|web-certificate\/authority(\?scope=[^&]*)?)$",
    r"^\/api\/hosts\/[^?]+$",
    r"^\/api\/guests\/[^?]+$",
    r"^\/api\/images\/[^?]+\/licenses$",
    r"^\/api\/jobs\/[^/?]+$",
    r"^\/api\/jobs\?open=true$",
    r"^\/api\/network\/topology(\?[^/]*)?$",
    r"^\/api\/model-service\/choices(\?host=[^&]*)?$",
    r"^\/api\/apps\/programs\/[^/?]+(\/fit)?$",
    r"^\/api\/catalog\/(?!look$|discovery$)[^/?]+(\/yaml)?$",
    r"^\/api\/cluster\/nodes\/[^/?]+\/(port|removal|controller(\?may=[^&]*)?)$",
    r"^\/api\/workloads\/[^/?]+(\/(backups|updates|recovery|firewall|publications|move-targets|relocate))?$",
    r"^\/api\/workloads\/[^/?]+\/reviews(\/[^/?]+)?$",
]
_OFFLINE = [re.compile(one) for one in OFFLINE]

# Set once a browser has been told to empty its cache: what an earlier version left there.
MARKER = "opstend_cache_cleared"


def unkept(request: Request, response: Response) -> None:
    """Say `no-store` for an answer under `/api/` that nothing may keep."""
    url = request.url
    if not url.path.startswith("/api/"):
        return
    if response.headers.get("cache-control", "").startswith("public"):
        return
    asked = f"{url.path}?{url.query}" if url.query else url.path
    opened = request.headers.get("sec-fetch-mode") == "navigate"
    if opened or not any(one.search(asked) for one in _OFFLINE):
        response.headers["Cache-Control"] = "no-store"


def never_cleared(request: Request) -> bool:
    """A browser that has not emptied its cache for this site yet."""
    return _browser(request) and MARKER not in request.cookies


def _browser(request: Request) -> bool:
    # Sent where `Clear-Site-Data` is honoured too. Other programs get no cookie they did
    # not ask for.
    return "sec-fetch-mode" in request.headers


def clear(request: Request, response: Response) -> None:
    """Tell the browser to empty its HTTP cache of this site. The offline copy stays."""
    response.headers["Clear-Site-Data"] = '"cache"'
    if _browser(request):
        response.set_cookie(
            MARKER, "1", max_age=10 * 365 * 86400, httponly=True, samesite="lax", path="/"
        )
