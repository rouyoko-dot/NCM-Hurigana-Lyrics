# -*- coding: utf-8 -*-
"""更新检查：只负责问 GitHub「最新版是多少」，不碰界面。

设计原则：
- 只用标准库 urllib，不新增任何第三方依赖；
- 只读取版本号和下载地址，绝不自动下载、绝不覆盖本地文件；
- 网络失败就抛异常，由调用方决定是"静默忽略"还是"提示用户"。
"""

import json
import re
import urllib.request
from dataclasses import dataclass

# GitHub 的「最新正式版」接口。草稿和预发布（prerelease）不会出现在这里。
API = "https://api.github.com/repos/rouyoko-dot/NCM-Hurigana-Lyrics/releases/latest"


@dataclass
class UpdateInfo:
    """一次检查的结果：有新版本时才会创建。"""
    version: str        # 最新版本号，例如 "1.1.4"
    notes: str          # Release 说明（可能为空）
    page_url: str       # Release 页面
    download_url: str   # 首选下载地址（zip 直链，没有 zip 时退回 Release 页面）


def _ver(text: str):
    """把 v1.1.4 这类写法变成 (1, 1, 4)，方便比较大小。

    只取前三个数字；缺的位补 0，保证 (1, 2) 能正常和 (1, 2, 0) 比较。
    """
    numbers = [int(x) for x in re.findall(r"\d+", text or "")][:3]
    while len(numbers) < 3:
        numbers.append(0)
    return tuple(numbers)


def fetch_latest(current_version: str, timeout: int = 5):
    """查询 GitHub 最新版本。

    返回 UpdateInfo（有新版本）或 None（已是最新/本地更新）。
    网络或解析失败会抛异常，交给调用方处理。
    """
    req = urllib.request.Request(
        API,
        headers={
            "User-Agent": f"NCM-Furigana-Lyrics/{current_version}",
            "Accept": "application/vnd.github+json",
        },
    )
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        data = json.load(resp)

    latest = str(data.get("tag_name", "")).lstrip("vV")
    if not latest:
        raise ValueError("GitHub 返回的版本号为空")
    # 已经是最新（或本地比线上还新）就不提示
    if _ver(latest) <= _ver(current_version):
        return None

    # 优先给 zip 直链，用户点一下就能下载；没有 zip 就用 Release 页面
    zip_asset = next(
        (a for a in data.get("assets", [])
         if str(a.get("name", "")).lower().endswith(".zip")),
        None,
    )
    page_url = str(data.get("html_url", "") or "")
    download_url = (zip_asset or {}).get("browser_download_url") or page_url
    return UpdateInfo(
        version=latest,
        notes=str(data.get("body", "") or ""),
        page_url=page_url,
        download_url=str(download_url or page_url),
    )
