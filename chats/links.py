"""hiddenly.org invite links: the page shown when the app isn't installed, and
the two files that let iPhone and Android open these links in the app."""
import mimetypes
from pathlib import Path

from django.http import FileResponse, Http404, JsonResponse
from django.shortcuts import render
from django.views.decorators.cache import cache_control

ASSETS = Path(__file__).resolve().parent / "link_assets"

APP = {
    "package": "com.johnworkspace.hiddenly",
    "ios_url": "https://apps.apple.com/app/id6846156646",
    "play_url": "https://play.google.com/store/apps/details?id=com.johnworkspace.hiddenly",
}

# iPhone: this app owns hiddenly.org/u links.
APPLE_APP_SITE_ASSOCIATION = {
    "applinks": {
        "apps": [],
        "details": [
            {"appID": "S63RJ2SBPM.com.johnworkspace.hiddenly", "paths": ["/u/*", "/u"]},
        ],
    },
}

# Android: the same, for apps signed with one of these keys (Play, then debug).
ASSET_LINKS = [
    {
        "relation": ["delegate_permission/common.handle_all_urls"],
        "target": {
            "namespace": "android_app",
            "package_name": "com.johnworkspace.hiddenly",
            "sha256_cert_fingerprints": [
                "C7:8C:A0:98:81:A4:28:FB:31:E0:A9:2F:3C:F2:E6:07:B8:D9:F8:73:6C:3D:75:B6:6C:E8:24:50:D8:3A:2D:F9",
                "E6:3D:07:A2:C5:1B:09:44:A9:5D:65:D4:D3:58:DF:82:56:67:D0:75:A9:AE:98:4E:AA:3E:B5:98:8D:38:69:59",
            ],
        },
    },
]


@cache_control(public=True, max_age=3600)
def apple_app_site_association(request):
    return JsonResponse(APPLE_APP_SITE_ASSOCIATION)


@cache_control(public=True, max_age=3600)
def asset_links(request):
    return JsonResponse(ASSET_LINKS, safe=False)


def _page(request, template, **context):
    return render(request, template, {
        **APP,
        "share_image": request.build_absolute_uri("/links/share.png"),
        "page_url": request.build_absolute_uri(request.path),
        **context,
    })


def profile_link(request):
    """/u/?id=5&n=Asha – "message me". The name comes from the link itself:
    nothing about the account is looked up, so ids can't be used to list users."""
    name = " ".join(request.GET.get("n", "").split())[:40]
    return _page(request, "links/profile.html", name=name)


def invite_link(request):
    return _page(request, "links/invite.html")


@cache_control(public=True, max_age=7 * 24 * 3600)
def link_asset(request, name):
    path = ASSETS / name
    # Only files straight inside link_assets, never "../settings.py".
    if path.parent != ASSETS or not path.is_file():
        raise Http404
    content_type = mimetypes.guess_type(name)[0] or "application/octet-stream"
    if name.endswith(".webp"):
        content_type = "image/webp"
    elif name.endswith(".ttf"):
        content_type = "font/ttf"
    return FileResponse(path.open("rb"), content_type=content_type)


def home(request):
    return _page(request, "links/home.html")
