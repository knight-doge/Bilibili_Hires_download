"""B 站接口：短链解析、视频信息、取流。"""
from __future__ import annotations

import re
from urllib.parse import urlparse

from .http import BiliError, api_get, new_session
from .models import Page, Video
from .wbi import sign

BV_RE = re.compile(r"(BV[0-9A-Za-z]{10})")
AV_RE = re.compile(r"av(\d+)", re.I)
EP_RE = re.compile(r"(?:ep|ss)(\d+)", re.I)

# 只允许这些主机展开短链；其他域名一律不发请求。
SHORT_LINK_HOSTS = frozenset({
    "b23.tv",
    "www.b23.tv",
    "bili2233.cn",
    "www.bili2233.cn",
})


def _is_short_link(url: str) -> bool:
    try:
        parsed = urlparse(url)
    except ValueError:
        return False
    host = (parsed.hostname or "").lower().rstrip(".")
    return parsed.scheme in ("http", "https") and host in SHORT_LINK_HOSTS


def resolve_url(session, url: str, *, allow_pgc: bool = False) -> str:
    """解析普通投稿链接，视频下载入口也可识别影视 ep/ss。"""
    url = url.strip()
    if allow_pgc and EP_RE.fullmatch(url):
        return url.lower()
    if BV_RE.fullmatch(url):
        return BV_RE.fullmatch(url).group(1)
    m = AV_RE.fullmatch(url)
    if m:
        return "av" + m.group(1)
    if url.startswith("http"):
        # 只按解析后的主机名精确判断短链，绝不把带登录态的 session 发给用户链接。
        if _is_short_link(url):
            try:
                with new_session() as anon:
                    r = anon.get(url, allow_redirects=True, timeout=15)
                    url = r.url
            except Exception as e:
                raise BiliError(-1, f"短链展开失败: {e}")
        if allow_pgc:
            parsed = urlparse(url)
            if parsed.hostname in {"www.bilibili.com", "bilibili.com"}:
                match = re.fullmatch(r"/bangumi/play/((?:ep|ss)\d+)/?", parsed.path)
                if match:
                    return match[1]
        m = BV_RE.search(url)
        if m:
            return m.group(1)
        m = AV_RE.search(url)
        if m:
            return "av" + m.group(1)
        m = EP_RE.search(url)
        if m:
            raise BiliError(-1, "番剧/影视（ep/ss）暂不支持，当前版本只处理普通投稿视频")
    raise BiliError(-1, f"无法识别的链接或 ID: {url}")


def get_video(session, vid: str) -> Video:
    params = {"bvid": vid} if vid.startswith("BV") else {"aid": vid[2:]}
    data = api_get(session, "/x/web-interface/view", params)["data"]
    pages = [
        Page(index=p["page"], cid=p["cid"], title=p.get("part") or f"P{p['page']}", duration=p.get("duration", 0))
        for p in data.get("pages") or [{"page": 1, "cid": data["cid"], "part": data["title"], "duration": data.get("duration", 0)}]
    ]
    return Video(
        bvid=data["bvid"],
        aid=data["aid"],
        title=data["title"],
        owner=(data.get("owner") or {}).get("name", ""),
        cover=data.get("pic", ""),
        pages=pages,
        pubdate=data.get("pubdate", 0),
        desc=data.get("desc", ""),
    )


def get_pgc_video(session, ref: str) -> Video:
    episode_id = int(ref[2:]) if ref.startswith("ep") else None
    params = {"ep_id": episode_id} if episode_id is not None else {"season_id": int(ref[2:])}
    data = api_get(session, "/pgc/view/web/season", params).get("result") or {}
    episodes = data.get("episodes") or []
    if episode_id is not None:
        extras = (ep for section in data.get("section") or [] for ep in section.get("episodes") or [])
        episode = next((ep for ep in episodes if ep.get("id") == episode_id), None)
        if episode is None:
            episode = next((ep for ep in extras if ep.get("id") == episode_id), None)
        episodes = [episode] if episode else []
    episodes = [ep for ep in episodes if ep.get("id")]
    if not episodes:
        raise BiliError(-1, "没有可识别的剧集")

    pages = [
        Page(index, int(ep.get("cid") or 0),
             ep.get("long_title") or ep.get("show_title") or ep.get("title") or f"第 {index} 集",
             (ep.get("duration") or 0) / 1000, ep_id=int(ep["id"]))
        for index, ep in enumerate(episodes, 1)
    ]
    title = data.get("title") or data.get("season_title") or ref
    if episode_id is not None:
        number = str(episodes[0].get("title") or "")
        prefix = f"第{number}集 " if number.isdecimal() else ""
        title += f" {prefix}{pages[0].title}"
    return Video(
        bvid=(episodes[0].get("bvid") or "") if episode_id is not None else "",
        aid=int(episodes[0].get("aid") or 0) if episode_id is not None else 0,
        title=title,
        owner=(data.get("up_info") or {}).get("uname", ""),
        cover=data.get("cover", ""),
        pages=pages,
        pgc_ref=ref,
    )


def get_video_playurl(session, video: Video, page: Page) -> dict:
    if page.ep_id is None:
        return get_playurl(session, video.bvid, page.cid)
    if not page.cid:
        raise BiliError(-1, "该剧集暂无可用播放资源")
    result = api_get(session, "/pgc/player/web/playurl", {
        "ep_id": page.ep_id, "cid": page.cid, "qn": 127,
        "fnval": 4048, "fnver": 0, "fourk": 1,
    }).get("result") or {}
    if result.get("is_preview"):
        raise BiliError(-1, "当前账号仅能试看，请使用拥有正片播放权限的账号")
    if result.get("is_drm"):
        raise BiliError(-1, "该剧集使用 DRM 保护，无法导出 MP4")
    if not result.get("dash"):
        message = result.get("message") or result.get("can_watch_reason")
        raise BiliError(-1, message or "当前账号没有可下载的剧集 DASH 流")
    return result


def get_playurl(session, bvid: str, cid: int, *, qn: int = 127) -> dict:
    """取 DASH 流；fnval=4048 才会带上杜比/Hi-Res 等全部音轨。"""
    params = sign(
        session,
        {
            "bvid": bvid,
            "cid": cid,
            "qn": qn,
            "fnval": 4048,
            "fnver": 0,
            "fourk": 1,
            "otype": "json",
            "platform": "pc",
        },
    )
    data = api_get(session, "/x/player/wbi/playurl", params)
    return data["data"]
