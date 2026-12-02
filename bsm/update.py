"""查询 GitHub 上的最新发布：用于“有新版本”提示，以及从发布页下载地图素材包。

只读 GitHub 公开 API，不上传任何本地信息；调用方负责放在后台线程里执行。
"""
import json
import re
from urllib.request import Request, urlopen

from .version import VERSION

REPO = "KaCarl19/APbetterMap"
LATEST_API = f"https://api.github.com/repos/{REPO}/releases/latest"
RELEASES_PAGE = f"https://github.com/{REPO}/releases/latest"
USER_AGENT = f"APbetterMap/{VERSION}"  # 如实标明是本软件发出的请求


def parse_version(tag):
    """'v1.2.10' -> (1, 2, 10)；无法识别时返回 None。"""
    match = re.fullmatch(r"v?(\d+)\.(\d+)(?:\.(\d+))?", str(tag).strip())
    if not match:
        return None
    return tuple(int(part or 0) for part in match.groups())


def is_newer(tag, current=VERSION):
    latest, now = parse_version(tag), parse_version(current)
    return bool(latest and now and latest > now)


def latest_release(timeout=8, opener=urlopen):
    """返回 {"tag", "page", "assets": [{"name", "url", "size"}]}；网络失败时抛出异常。"""
    request = Request(LATEST_API, headers={"Accept": "application/vnd.github+json", "User-Agent": USER_AGENT})
    with opener(request, timeout=timeout) as reply:
        payload = json.loads(reply.read(2_000_000).decode("utf-8"))
    assets = [{"name": a.get("name", ""), "url": a.get("browser_download_url", ""), "size": int(a.get("size") or 0)}
              for a in payload.get("assets", []) if isinstance(a, dict)]
    return {"tag": str(payload.get("tag_name", "")), "page": str(payload.get("html_url") or RELEASES_PAGE),
            "assets": assets}


def assets_bundle(release):
    """从发布信息里挑出地图素材包（APbetterMap-assets-*.zip）。"""
    for asset in release.get("assets", []):
        if re.fullmatch(r"APbetterMap-assets-v?[\d.]+\.zip", asset["name"]) and asset["url"].startswith("https://"):
            return asset
    return None
