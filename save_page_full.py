#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
save_page_full.py —— 把「已登录的完整页面」离线归档成本地可浏览的 HTML 站点。

为什么不是简单的 "另存为网页"：
  1. 复用本机 Chrome 的登录态（自动复制 profile 副本，或连接已有 CDP 端口），不需要重新登录；
  2. 全量录制浏览器会话里的每一个网络响应（HTML/CSS/JS/图片/字体/XHR/fetch/JSON），落地到 assets/；
  3. 把渲染后的 DOM 保存为静态快照，并把所有 URL 改写成本地相对路径（含 srcset / 内联 style / CSS url()）；
  4. 特殊处理 blob: iframe —— 把 iframe 内部的 DOM 单独落地成 HTML，替换掉本地无法复现的 blob URL；
  5. 自动遍历菜单 / tab / 目录树节点，逐个点击后保存「每个状态」的快照 + 全页截图；
  6. 从录制到的 JSON/JS/CSS 里再提取资源地址做「补抓」，把未主动加载的图片、原型页面等也全部拉下来；
  7. 额外产出 MHTML 单文件备份、尽力而为的「原始页面」重建版，以及一个纯相对路径的本地查看器 index.html。

设计树 / 设计稿（board）模式（links.json 的生成完全内建在本脚本中）：
    8. 从团队设计页递归下钻全部项目文件夹（用 /api/nodes?parent_id=...），
       直到收敛到 detail 原型或 board 设计稿，产出结构化清单 links.json；
       同时写出 README.md 说明与 tree.json 原始节点快照，全过程不依赖外部脚本；
    9. board 页面画布是 canvas，改从 /api/designs/<id>/screens 拿画板清单，
       下载每张原图并生成离线查看器；
   10. 批量导出时按节点 display_path 的目录层级落盘，本地结构与线上项目树一致。

用法：
    # 只生成 links.json（内建爬树，无需任何外部脚本）
    python3 save_page_full.py --design-tree 'https://codesign.qq.com/app/design?team_id=<TEAM_ID>' --out ./tree
    # 一次命令：爬树 + 生成清单 + 导出（--export-all 全量，--export N 小规模验证）
    python3 save_page_full.py --design-tree '<入口URL>' --out ./tree --export-all
    python3 save_page_full.py --from-links ./tree/links.json --export 2 --only-type board
    # 单个页面导出（自动识别原型 detail / 设计稿 board）
    python3 save_page_full.py 'https://codesign.qq.com/app/prototype/<ID>/detail' --out ./archive
    python3 save_page_full.py 'https://codesign.qq.com/app/design/<ID>/board' --out ./archive
    python3 save_page_full.py <URL> --cdp http://127.0.0.1:9222

依赖：
    pip install -r requirements.txt   （不需要下载 Chromium，脚本直接调用系统 Chrome）

打开产物：
    双击 <输出目录>/index.html 即可，全部内容为相对路径，file:// 下可直接浏览。
"""

from __future__ import annotations

import argparse
import hashlib
import json
import mimetypes
import os
import re
import shutil
import sys
import tempfile
import time
import traceback
from datetime import datetime
from pathlib import Path
from urllib.parse import urljoin, urlparse, unquote

# 延迟到真正启动浏览器时再校验，便于纯函数（links.json 构造等）在无依赖环境下被导入测试
try:
    from playwright.sync_api import sync_playwright
except ImportError:
    sync_playwright = None

try:
    import requests
except ImportError:
    requests = None  # 降级到标准库 urllib

__version__ = "1.0.0"


def require_playwright():
    """启动浏览器前的依赖检查（导入模块本身不要求已安装 playwright）。"""
    if sync_playwright is None:
        sys.exit("缺少依赖，请先执行： python3 -m pip install -r requirements.txt")
    return sync_playwright().start()


UA = ("Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 "
      "(KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36")


# ---------------------------------------------------------------- 常量 / 工具

CHROME_CANDIDATES = [
    "/Applications/Google Chrome.app/Contents/MacOS/Google Chrome",
    "/Applications/Microsoft Edge.app/Contents/MacOS/Microsoft Edge",
    "/Applications/Chromium.app/Contents/MacOS/Chromium",
    "/usr/bin/google-chrome",
    "/usr/bin/chromium",
]
CHROME_PROFILE_CANDIDATES = [
    Path.home() / "Library/Application Support/Google/Chrome",
    Path.home() / ".config/google-chrome",
    Path.home() / "AppData/Local/Google/Chrome/User Data",
]
# 复制这些文件/目录即可带上 cookie、localStorage、登录态
PROFILE_FILES = [
    "Local State",
    "Default/Cookies", "Default/Cookies-journal",
    "Default/Preferences", "Default/Secure Preferences",
    "Default/Login Data", "Default/Login Data-journal",
    "Default/Web Data",
]
PROFILE_DIRS = [
    "Default/Local Storage", "Default/Session Storage",
]
# 体积大、一般不影响 cookie 登录态，用 --full-profile 才复制
PROFILE_HEAVY_DIRS = [
    "Default/IndexedDB", "Default/Service Worker", "Default/File System",
    "Default/Cache", "Default/Code Cache",
]

EXT_BY_CT = {
    "text/html": ".html", "text/css": ".css", "text/javascript": ".js",
    "application/javascript": ".js", "application/x-javascript": ".js",
    "application/json": ".json", "text/json": ".json",
    "image/png": ".png", "image/jpeg": ".jpg", "image/gif": ".gif",
    "image/svg+xml": ".svg", "image/webp": ".webp", "image/x-icon": ".ico",
    "font/woff": ".woff", "font/woff2": ".woff2", "application/font-woff": ".woff",
    "application/octet-stream": ".bin", "text/plain": ".txt",
    "video/mp4": ".mp4", "application/pdf": ".pdf",
}
TEXT_CT_PREFIX = ("text/", "application/json", "application/javascript", "application/x-javascript")
REWRITABLE_EXT = {".html", ".htm", ".css", ".json", ".js", ".txt", ".svg", ".xml"}
ASSET_EXT_RE = re.compile(r"\.(?:png|jpe?g|gif|svg|webp|ico|bmp|avif|css|js|json|txt|html?|woff2?|ttf|eot|otf|mp4|pdf|m3u8|ts)(?:\?|#|$)", re.I)
URL_RE = re.compile(r"https?://[^\s\"'<>\\\)\]\}]+", re.I)
PATH_RE = re.compile(r"[\"'(]\s*(/(?:[A-Za-z0-9_\-./%一-龥]+)\.(?:png|jpe?g|gif|svg|webp|ico|css|js|json|txt|html?|woff2?|ttf|mp4))\b", re.I)

DANGER_WORDS = ("删除", "退出", "登出", "注销", "移除", "清空", "回收站", "永久",
                "logout", "sign out", "delete", "destroy", "revoke", "trash",
                "解绑", "解绑", "停用", "解散", "转移", "重置密码")
NAV_CANDIDATE_SELECTORS = [
    '[role="tab"]', '[role="menuitem"]', '[data-role="tab"]', '[data-tab]',
    '.t-tree__label', '.ant-tabs-tab', '.el-tabs__item', '.t-tabs__nav-item',
    '[class*="tree__label"]', '[class*="menu__item"]', '[class*="menu-item"]',
    '[class*="nav__item"]', '[class*="nav-item"]', '[class*="tab-item"]',
    '[class*="tab__item"]', '[class*="sidebar"] [class*="item"]',
]


def log(msg: str = "") -> None:
    print(f"[{datetime.now():%H:%M:%S}] {msg}", flush=True)


# 从 IM / 文档复制命令时，首尾引号常被转成中文引号，shell 会把它当成参数内容
URL_WRAPPERS = "'\"‘’“”`\u200b\u200c\u200d\ufeff\u00a0"


def clean_url(s: str) -> str:
    """剥除 URL 首尾的引号（含中文全角引号）与零宽 / 不可见字符。"""
    s = str(s or "")
    for _ in range(8):
        t = s.strip().strip(URL_WRAPPERS).strip()
        if t == s:
            break
        s = t
    return s


def require_http_url(s: str, label: str = "URL") -> str:
    s = clean_url(s)
    if not s.startswith(("http://", "https://")):
        sys.exit(
            f"{label} 不是合法的 http(s) 地址：{s!r}\n"
            "  提示：从文档 / 聊天窗口复制命令时，首尾引号容易被转成中文引号 ‘ ’ “ ”；\n"
            "        shell 会把它当成 URL 的一部分。请改用英文半角引号，或直接不加引号。")
    return s


def safe_name(s: str, maxlen: int = 60) -> str:
    s = re.sub(r"[\r\n\t]+", " ", s or "").strip()
    s = re.sub(r"[^\w\u4e00-\u9fa5\-\.\[\]（）() ]+", "_", s)
    return (s[:maxlen] or "state").strip().strip(".").replace(" ", "_")


def guess_ext(url: str, content_type: str) -> str:
    p = urlparse(url).path
    ext = os.path.splitext(unquote(p))[1].lower()
    if len(ext) <= 6 and ext.isascii():
        return ext
    ct = (content_type or "").split(";")[0].strip().lower()
    if ct in EXT_BY_CT:
        return EXT_BY_CT[ct]
    return mimetypes.guess_extension(ct) or ".bin"


def is_text(ext: str, ct: str) -> bool:
    return ext in (".html", ".htm", ".css", ".json", ".js", ".txt", ".svg", ".xml", ".mjs") or \
           (ct or "").lower().startswith(TEXT_CT_PREFIX)


def find_chrome(explicit: str = "") -> str | None:
    if explicit:
        p = Path(explicit).expanduser()
        return str(p) if p.exists() else None
    for c in CHROME_CANDIDATES:
        if os.path.exists(c):
            return c
    return None


def find_profile() -> Path | None:
    for p in CHROME_PROFILE_CANDIDATES:
        if (p / "Default" / "Cookies").exists():
            return p
    return None


def clone_profile(src: Path, dst: Path, heavy: bool = False) -> None:
    """复制登录态到独立目录：不干扰正在运行的 Chrome，也不改动原 profile。

    默认只复制 cookie / localStorage 等小块文件（秒级）；IndexedDB、缓存等
    大目录只在 --full-profile 时复制。
    """
    dst.mkdir(parents=True, exist_ok=True)
    (dst / "Default").mkdir(exist_ok=True)
    for f in PROFILE_FILES:
        s = src / f
        if s.exists():
            try:
                shutil.copy2(s, dst / f)
            except OSError:
                pass
    for d in PROFILE_DIRS + (PROFILE_HEAVY_DIRS if heavy else []):
        s = src / d
        if s.is_dir():
            try:
                shutil.copytree(s, dst / d, dirs_exist_ok=True)
            except OSError:
                pass


# ---------------------------------------------------------------- 归档器核心

class Archiver:
    def __init__(self, args, out: Path):
        self.args = args
        self.out = out
        self.assets_dir = out / "assets"
        self.states_dir = out / "states"
        self.shots_dir = out / "shots"
        self.original_dir = out / "original"
        for d in (self.assets_dir, self.states_dir, self.shots_dir, self.original_dir):
            d.mkdir(parents=True, exist_ok=True)

        self._rel_cache: dict[tuple[str, str], str] = {}
        self._cookies: list[dict] = []
        self.image_ref_map: dict[str, str] = {}   # 原型相对路径 -> 绝对资源 URL
        self.url_map: dict[str, str] = {}        # 绝对 URL -> assets/xx/yyy.ext
        self.asset_meta: dict[str, dict] = {}   # relpath -> 元信息
        self.text_cache: dict[str, str] = {}    # relpath -> 文本内容（供补抓/改写）
        self.known_hosts: set[str] = set()
        self.states: list[dict] = []
        self.key_state: dict[str, int] = {}     # data-arch-key -> states 数组下标
        self.stats = {"responses": 0, "assets": 0, "bytes": 0, "fetched": 0, "errors": 0}
        self.ctx = None
        self.browser = None
        self.page = None
        self.pw = None

    # ---------------- 资源录制

    def record(self, url: str, body: bytes, content_type: str = "", status: int = 200) -> str | None:
        """把一个响应落到 assets/，返回相对路径。同 URL 只存一次。"""
        if not url or not url.startswith(("http://", "https://")):
            return None
        if url in self.url_map:
            return self.url_map[url]
        if body is None or status >= 400 or len(body) > self.args.max_asset_mb * 1024 * 1024:
            return None
        ext = guess_ext(url, content_type)
        h = hashlib.sha1(url.encode("utf-8")).hexdigest()
        rel = f"assets/{h[:2]}/{h[2:18]}{ext}"
        path = self.out / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        try:
            path.write_bytes(body)
        except OSError:
            return None
        self.url_map[url] = rel
        self.asset_meta[rel] = {"url": url, "type": content_type, "size": len(body), "ext": ext}
        self.stats["assets"] += 1
        self.stats["bytes"] += len(body)
        host = urlparse(url).netloc
        if host:
            self.known_hosts.add(host)
        if is_text(ext, content_type) and len(body) < 3_000_000:
            self.text_cache[rel] = body.decode("utf-8", "ignore")
        return rel

    def on_response(self, r) -> None:
        self.stats["responses"] += 1
        try:
            url = r.url
            if url.startswith("blob:") or url.startswith("data:"):
                return
            self.record(url, r.body(), r.headers.get("content-type", ""), r.status)
        except Exception:
            self.stats["errors"] += 1

    # ---------------- URL 改写

    def rel(self, target_rel: str, from_dir: str) -> str:
        """计算 from_dir（相对 out 的目录）到 assets 内某文件的相对路径。"""
        key = (target_rel, from_dir)
        if key not in self._rel_cache:
            self._rel_cache[key] = os.path.relpath(target_rel, from_dir).replace(os.sep, "/")
        return self._rel_cache[key]

    def rewrite(self, text: str, from_dir: str) -> str:
        """把文本里出现过的绝对 URL 全改成本地相对路径（一次扫描，不走 O(资源数×全文)）。"""
        if not text or not self.url_map:
            return text

        def repl(m: re.Match) -> str:
            raw = m.group(0)
            u = raw.rstrip(".,;:!?)\\\"'")
            rel = self.url_map.get(u)
            if not rel:
                return raw
            return self.rel(rel, from_dir) + raw[len(u):]

        return URL_RE.sub(repl, text)

    def fix_base(self, html: str) -> str:
        """移除 <base href="/app/"> 之类的标签，否则 file:// 下相对路径会被解析到错误根目录。"""
        return re.sub(r"<base\b[^>]*>\s*", "", html, flags=re.I)

    @staticmethod
    def clean_orphan_script(html: str) -> str:
        """清掉剥离脚本后残留的「孤立 </script> + JS 源码文本」。

        Axure 等页面的内联脚本里会写 document.write('...') 甚至 '</script>' 字面量，
        非贪婪的 <script>...</script> 正则会在字符串内部提前闭合，剩下的 JS 源码
        就变成页面里可见的一大段文本。特征：全文没有 <script 开标签，却有 </script>。
        """
        for _ in range(3):
            m = re.search(r"</script\s*>", html, re.I)
            if not m:
                break
            pre = html[:m.start()]
            if "<script" in pre.lower():
                break  # 有开标签，属正常闭合，交给调用方
            i = pre.find("$axure.utils.curry")
            if i < 0:
                html = html[:m.start()] + html[m.end():]
                break
            start = pre.rfind(">", 0, i) + 1  # 保留 document.write 写出的 <link> 等标签
            html = html[:start] + html[m.end():]
        return html

    def strip_scripts(self, html: str) -> str:
        html = re.sub(r"<script\b[^>]*>[\s\S]*?</script\s*>", "", html, flags=re.I)
        html = re.sub(r"<script\b[^>]*/\s*>", "", html, flags=re.I)
        html = re.sub(r"<link\b[^>]*rel=[\"'](?:modulepreload|preload)[\"'][^>]*>", "", html, flags=re.I)
        html = re.sub(r"<meta\b[^>]*http-equiv=[\"']refresh[\"'][^>]*>", "", html, flags=re.I)
        return self.clean_orphan_script(html)

    # ---------------- 快照

    # 注入到快照 HTML：把页面内原本的菜单/tab/目录节点变成可点击的切换入口。
    # 快照剥掉了原站 JS，节点本身是死的；这里只做一件事——把稳定 key 通过
    # postMessage 交给外层查看器，由查看器换到对应状态。不依赖网络、不依赖原站逻辑。
    NAV_SWITCH_JS = """<script data-arch-nav>(function(){
  if (window.__archNav) return; window.__archNav = true;
  var s = document.createElement('style');
  s.textContent = '[data-arch-key],.t-tree__label,[role="tab"],[role="menuitem"]{cursor:pointer}'
    + '[data-arch-key]:hover{outline:1px dashed #4a7cff;outline-offset:1px}';
  (document.head || document.documentElement).appendChild(s);
  document.addEventListener('click', function(e){
    var el = e.target && (e.target.nodeType === 1 ? e.target : e.target.parentElement);
    if (!el || !el.closest) return;
    el = el.closest('[data-arch-key], .t-tree__label, [role="tab"], [role="menuitem"]');
    if (!el) return;
    var k = el.getAttribute('data-arch-key') || '';
    var t = (el.innerText || el.textContent || '').trim().replace(/\\s+/g, ' ').slice(0, 80);
    if (!k && !t) return;
    try { (window.parent !== window ? window.parent : window)
            .postMessage({__arch_switch:k, __arch_text:t}, '*'); }
    catch (err) {}
  }, true);
})();</script>"""

    def inject_nav_switch(self, html: str) -> str:
        if "__archNav" in html:
            return html
        # 用 lambda 作替换体：脚本里含 \s 等反斜杠，直接当替换字符串会被 re 解析成转义
        if re.search(r"</body\s*>", html, re.I):
            return re.sub(r"</body\s*>", lambda m: self.NAV_SWITCH_JS + "</body>",
                          html, count=1, flags=re.I)
        if re.search(r"</html\s*>", html, re.I):
            return re.sub(r"</html\s*>", lambda m: self.NAV_SWITCH_JS + "</html>",
                          html, count=1, flags=re.I)
        return html + self.NAV_SWITCH_JS

    def dedup_html(self, html: str) -> str:
        """内容哈希去重：相同 DOM 只落一份。SPA 换 tab 时主页面 DOM 常常不变。"""
        h = hashlib.sha1(html.encode("utf-8", "ignore")).hexdigest()[:20]
        rel = f"states/{h}.html"
        p = self.out / rel
        if not p.exists():
            p.write_text(html, encoding="utf-8", errors="ignore")
        return rel

    def dedup_shot(self, data: bytes) -> str:
        h = hashlib.sha1(data).hexdigest()[:20]
        rel = f"shots/{h}.png"
        p = self.out / rel
        if not p.exists():
            p.write_bytes(data)
        return rel

    def save_frames(self, page) -> tuple[dict[str, str], list[str], list[str]]:
        """把子 frame（含 blob: iframe）的 DOM 落地，返回 (url->相对路径, 顺序列表, 各 frame 标题)。"""
        mapping: dict[str, str] = {}
        order: list[str] = []
        titles: list[str] = []
        for f in page.frames:
            if f == page.main_frame:
                continue
            try:
                html = f.content()
            except Exception:
                continue
            html = self.fix_base(self.rewrite(html, "states"))
            if not self.args.keep_js:
                html = self.strip_scripts(html)
            rel = self.dedup_html(html)
            mapping[f.url] = rel
            order.append(rel)
            t = re.search(r"<title[^>]*>(.*?)</title\s*>", html, re.I | re.S)
            titles.append(t.group(1).strip() if t else "")
        return mapping, order, titles

    def snapshot(self, page, state_id: str, label: str, note: str = "") -> dict | None:
        try:
            html = page.content()
        except Exception as e:
            log(f"  ! 取 DOM 失败: {e}")
            return None
        frame_map, frame_order, frame_titles = self.save_frames(page)
        html = self.fix_base(self.rewrite(html, "states"))
        # blob: iframe 的 src 换成落地后的 frame HTML
        for furl, rel in frame_map.items():
            if furl in html:
                html = html.replace(furl, os.path.basename(rel))
        if frame_order:
            blobs = re.findall(r"((?:src|data-src)=[\"'])(blob:[^\"']+)([\"'])", html, flags=re.I)
            for i, (pre, b, post) in enumerate(blobs[:len(frame_order)]):
                html = html.replace(pre + b + post,
                                    pre + os.path.basename(frame_order[i]) + post)
        if not self.args.keep_js:
            html = self.strip_scripts(html)
        html = self.inject_nav_switch(html)
        html_rel = self.dedup_html(html)

        shot = ""
        if not self.args.no_shots:
            try:
                shot = self.dedup_shot(page.screenshot(full_page=True,
                                                       animations="disabled", timeout=60000))
            except Exception as e:
                log(f"  ! 截图失败: {str(e)[:100]}")
        st = {"id": state_id, "label": label, "html": html_rel,
              "shot": shot, "frames": frame_order, "frame_title": frame_titles[0] if frame_titles else "",
              "note": note, "size": len(html)}
        self.states.append(st)
        return st

    # ---------------- 状态枚举 / 遍历

    CANDIDATE_JS = r"""(sels) => {
      const out = [], seen = new Set(), textSeen = {};
      const h = (s) => { let x = 5381;
        for (let i = 0; i < s.length; i++) x = ((x << 5) + x + s.charCodeAt(i)) >>> 0;
        return x.toString(36); };
      sels.forEach(sel => {
        let els = [];
        try { els = [...document.querySelectorAll(sel)]; } catch (e) { return; }
        els.slice(0, 400).forEach(el => {
          if (seen.has(el)) return;
          const r = el.getBoundingClientRect();
          if (r.width < 2 || r.height < 2) return;
          const cs = getComputedStyle(el);
          if (cs.visibility === 'hidden' || cs.display === 'none' || cs.opacity === '0') return;
          const txt = (el.innerText || el.textContent || '').trim().replace(/\s+/g, ' ');
          if (!txt || txt.length > 80) return;
          seen.add(el);
          // 稳定标识：只依赖"文本内容 + 该文本出现序号"，不依赖 DOM 遍历次序。
          // 用 arch_0/arch_1 这类序号在 SPA 重渲染后会发生漂移，导致点错菜单。
          const n = textSeen[txt] = (textSeen[txt] || 0) + 1;
          const key = 'k' + h(txt) + '_' + n;
          el.setAttribute('data-arch-key', key);
          out.push({key, sel, text: txt});
        });
      });
      return out;
    }"""

    def collect_candidates(self, page) -> list[dict]:
        """一次性在页面里枚举去重后的可点击元素，并打上稳定标记。"""
        sels = list(NAV_CANDIDATE_SELECTORS) + list(self.args.selector or [])
        try:
            found = page.evaluate(self.CANDIDATE_JS, sels)
        except Exception as e:
            log(f"  ! 枚举候选失败: {str(e)[:100]}")
            return []
        for i, c in enumerate(found):
            c["ord"] = i
        found = [c for c in found if not any(w in c["text"].lower() for w in DANGER_WORDS)]
        # 目录树节点优先（内容型页面切换），其次 tab，最后普通菜单
        found.sort(key=lambda c: (0 if "tree" in c["sel"] else (1 if "tab" in c["sel"] else 2),
                                  c["ord"]))
        return found[: self.args.max_states]

    def frame_src(self, page) -> str:
        try:
            return page.evaluate("() => { const e = document.querySelector('iframe');"
                                 " return e ? (e.getAttribute('src') || '') : ''; }")
        except Exception:
            return ""

    def wait_frame_images(self, page, max_ms: int = 3500) -> bool:
        """等 Axure 运行时把 images/xxx.png 相对路径改写成 CDN 地址、且图片加载完。

        只等 DOMContentLoaded 会抓到 JS 改写前的 HTML，图片全是坏的相对路径，
        截图也会是空白的。
        """
        for _ in range(max_ms // 250):
            try:
                fs = [f for f in page.frames if f != page.main_frame]
                if fs:
                    st = fs[0].evaluate("""() => {
                      const im = [...document.querySelectorAll('img')].filter(i => i.getAttribute('src'));
                      return { total: im.length,
                               rel: im.filter(i => /^images\\//.test(i.getAttribute('src'))).length,
                               ready: im.filter(i => i.complete && i.naturalWidth > 0).length };
                    }""")
                    if st["total"] > 0 and st["rel"] == 0 and st["ready"] >= st["total"] * 0.8:
                        return True
            except Exception:
                pass
            page.wait_for_timeout(250)
        return False

    def wait_frame_settle(self, page, before_src: str) -> bool:
        """点击后等内层 iframe 真正换页并加载完成，再抓快照。

        Axure 这类原型通过 blob: iframe 异步加载页面，固定 sleep 会抓到上一个页面内容。
        分组/展开类节点不换页，这里快速返回 False 不阻塞。
        """
        for _ in range(14):  # 最多约 2.8s
            cur = self.frame_src(page)
            if cur and cur != before_src:
                try:
                    for f in page.frames:
                        if f != page.main_frame:
                            f.wait_for_load_state("domcontentloaded", timeout=4000)
                except Exception:
                    pass
                self.wait_frame_images(page)
                return True
            page.wait_for_timeout(200)
        return False

    def crawl_states(self, page, base_url: str) -> None:
        cands = self.collect_candidates(page)
        log(f"发现 {len(cands)} 个可切换状态（菜单 / tab / 目录节点）")
        origin = urlparse(base_url)
        for k, c in enumerate(cands, 1):
            sid = f"{k:03d}"
            before_url = page.url
            before_src = self.frame_src(page)
            try:
                # SPA 重渲染会清掉标记，每次点击前按稳定 key 幂等重打
                self.collect_candidates(page)
                sel = f'[data-arch-key="{c["key"]}"]'
                try:
                    page.locator(sel).first.click(timeout=3000, force=True)
                except Exception:
                    ok = page.evaluate(
                        "(k) => { const e = document.querySelector('[data-arch-key=\"'+k+'\"]');"
                        " if (e) { e.click(); return true; } return false; }", c["key"])
                    if not ok:
                        raise RuntimeError("找不到目标元素")
            except Exception as e:
                log(f"  [{sid}] 跳过（点击失败 {str(e)[:60]}）")
                continue
            if urlparse(page.url).netloc and urlparse(page.url).netloc != origin.netloc:
                log(f"  [{sid}] 跳过（发生跨站跳转）")
                try:
                    page.goto(base_url, wait_until="domcontentloaded", timeout=30000)
                    page.wait_for_timeout(1200)
                except Exception:
                    pass
                continue
            if page.url != before_url and urlparse(page.url).path != origin.path:
                log(f"  [{sid}] 跳过（离开目标页）")
                try:
                    page.goto(base_url, wait_until="domcontentloaded", timeout=30000)
                    page.wait_for_timeout(1200)
                except Exception:
                    pass
                continue
            changed = self.wait_frame_settle(page, before_src)
            st = self.snapshot(page, sid, c["text"], note=c["sel"])
            if st:
                self.key_state[c["key"]] = len(self.states) - 1
                ft = st.get("frame_title", "")
                warn = ""
                if changed and ft and c["text"][:6] and c["text"][:6] not in ft:
                    warn = f"  ⚠ 内容不符(抓到 {ft[:26]})"
                elif not changed:
                    warn = "  (分组/展开，不换页)"
                log(f"  [{sid}] {c['text'][:40]}  DOM {st['size']//1024}KB"
                    + (f"  截图✓" if st["shot"] else "") + warn)
        # 回到初始状态
        try:
            page.goto(base_url, wait_until="domcontentloaded", timeout=30000)
            page.wait_for_timeout(self.args.wait)
        except Exception:
            pass

    # ---------------- 补抓：从已录制的文本资源里发现新 URL

    def discover_urls(self, extra_texts: list[str]) -> list[str]:
        out: list[str] = []
        hosts = self.known_hosts
        # 相对路径只需要尝试真正承载资源的少数 host，避免 × 全部域名造成海量 404
        from collections import Counter
        cnt = Counter(urlparse(u).netloc for u in self.url_map)
        asset_hosts = [h for h, _ in cnt.most_common(4)]
        for text in list(self.text_cache.values()) + extra_texts:
            for u in URL_RE.findall(text):
                u = u.rstrip(".,;:!?)\\\"'")
                parts = u.split("/")
                if len(parts) > 2 and ("[" in parts[2] or "]" in parts[2]):
                    continue  # 跳过 IPv6 / 模板占位等非法 URL
                try:
                    host = urlparse(u).netloc
                except ValueError:
                    continue
                if host in hosts and ASSET_EXT_RE.search(u):
                    out.append(u)
            for m in PATH_RE.finditer(text):
                p = m.group(1)
                for host in asset_hosts:
                    out.append(f"https://{host}{p}")
        return list(dict.fromkeys(out))

    def cookie_header(self, url: str) -> str:
        host = urlparse(url).netloc
        parts = []
        for c in self._cookies:
            dom = (c.get("domain") or "").lstrip(".")
            if dom and (host == dom or host.endswith("." + dom)):
                parts.append(f"{c.get('name')}={c.get('value')}")
        return "; ".join(parts)

    def fetch_one(self, url: str):
        """并发补抓单个资源，返回 (status, content-type, body)。"""
        headers = {"User-Agent": UA, "Referer": self.args.url,
                   "Accept": "*/*", "Cookie": self.cookie_header(url)}
        timeout = 8
        if requests is not None:
            r = requests.get(url, headers=headers, timeout=timeout, allow_redirects=True)
            return r.status_code, r.headers.get("Content-Type", ""), r.content
        import urllib.request
        req = urllib.request.Request(url, headers=headers)
        with urllib.request.urlopen(req, timeout=timeout) as r:
            return r.status, r.headers.get("Content-Type", ""), r.read(self.args.max_asset_mb * 1024 * 1024 + 1)

    def fetch_missing(self, page) -> None:
        from concurrent.futures import ThreadPoolExecutor, as_completed
        try:
            self._cookies = self.ctx.cookies()
        except Exception:
            self._cookies = []
        # 快照 HTML 里的内联 <style> 也藏着大量未加载的静态资源
        extra: list[str] = []
        for p in list(self.states_dir.glob("*.html")) + list(self.original_dir.glob("*.html")):
            try:
                extra.append(p.read_text(encoding="utf-8", errors="ignore"))
            except OSError:
                pass
        for rnd in range(self.args.fetch_rounds):
            todo = [u for u in self.discover_urls(extra) if u not in self.url_map][: self.args.max_fetch]
            if not todo:
                break
            log(f"补抓第 {rnd+1} 轮：{len(todo)} 个候选资源（{self.args.workers} 并发）")
            got: dict[str, tuple[str, bytes]] = {}
            with ThreadPoolExecutor(max_workers=self.args.workers) as ex:
                futs = {ex.submit(self.fetch_one, u): u for u in todo}
                for fu in as_completed(futs):
                    u = futs[fu]
                    try:
                        status, ct, body = fu.result()
                        if status < 400 and body:
                            got[u] = (ct, body)
                    except Exception:
                        self.stats["errors"] += 1
            added = 0
            for u, (ct, body) in got.items():
                if self.record(u, body, ct, 200):
                    added += 1
                    self.stats["fetched"] += 1
            log(f"  新增 {added} 个资源；累计 {self.stats['assets']} 个")
            if added == 0:
                break

    def build_image_ref_map(self) -> None:
        """从原型资源清单 JSON（如 Axure 的 data.json）里读「相对路径 -> 绝对 URL」映射。

        Axure 页面 HTML 里写的是 images/页面名/u8.svg 这类相对路径，运行时由 JS 换成 CDN
        地址；清单里保存了完整对应关系。即使某一帧抓在 JS 改写之前，也能离线补齐。
        """
        from collections import Counter
        from concurrent.futures import ThreadPoolExecutor, as_completed
        pairs: list[tuple[str, str]] = []
        for rel, meta in self.asset_meta.items():
            if meta["ext"] != ".json" or meta["size"] > 3_000_000:
                continue
            try:
                d = json.loads((self.out / rel).read_text(encoding="utf-8", errors="ignore"))
            except Exception:
                continue
            if isinstance(d, dict) and isinstance(d.get("images"), dict):
                for k, v in d["images"].items():
                    if isinstance(v, dict) and v.get("path"):
                        pairs.append((k, v["path"]))
        if not pairs:
            return

        def path_index() -> dict[str, str]:
            idx: dict[str, str] = {}
            for u in self.url_map:
                idx.setdefault(urlparse(u).path, u)
            return idx

        idx = path_index()
        votes = Counter(urlparse(u).netloc for u in self.url_map if "/prototypes/" in urlparse(u).path)
        cdn = [h for h, _ in votes.most_common(2)] or sorted(self.known_hosts)[:2]
        todo = list(dict.fromkeys(
            f"https://{h}{p}" for _, p in pairs if p not in idx for h in cdn))[:400]
        if todo:
            if not self._cookies:
                try:
                    self._cookies = self.ctx.cookies()
                except Exception:
                    pass
            got: dict[str, tuple[str, bytes]] = {}
            with ThreadPoolExecutor(max_workers=self.args.workers) as ex:
                futs = {ex.submit(self.fetch_one, u): u for u in todo}
                for fu in as_completed(futs):
                    try:
                        s, ct, body = fu.result()
                        if s < 400 and body:
                            got[futs[fu]] = (ct, body)
                    except Exception:
                        pass
            for u, (ct, body) in got.items():
                if self.record(u, body, ct, 200):
                    self.stats["fetched"] += 1
            idx = path_index()
        for k, p in pairs:
            u = idx.get(p)
            if u:
                self.image_ref_map[k] = u
        log(f"原型资源清单：{len(pairs)} 条映射，可本地化 {len(self.image_ref_map)} 条")

    def rewrite_image_refs(self, text: str, from_dir: str) -> str:
        """把 HTML 里 images/xxx/u8.svg 之类相对引用改到本地 assets。"""
        if not text or not self.image_ref_map:
            return text
        pat = re.compile(r"((?:src|href|data-src)=[\"'])([^\"']+?)([\"'])", re.I)

        def repl(m: re.Match) -> str:
            v = m.group(2)
            u = self.image_ref_map.get(v) or self.image_ref_map.get(unquote(v))
            if not u or u not in self.url_map:
                return m.group(0)
            return m.group(1) + self.rel(self.url_map[u], from_dir) + m.group(3)

        return pat.sub(repl, text)

    def rewrite_states(self) -> None:
        """补抓到新资源后，把已经落地的快照 HTML 再改写一遍。"""
        n = 0
        for d, folder in (("states", self.states_dir), ("original", self.original_dir)):
            for p in folder.glob("*.html"):
                try:
                    old = p.read_text(encoding="utf-8", errors="ignore")
                except OSError:
                    continue
                new = self.rewrite_image_refs(
                    self.rewrite_css_relative(self.rewrite(old, d), d), d)
                if new != old:
                    p.write_text(new, encoding="utf-8", errors="ignore")
                    n += 1
        log(f"回写改写 {n} 个快照 HTML")

    def build_basename_index(self) -> None:
        """文件名 -> 本地资源路径，用于把 CSS 里的相对 url() 也指向已录制的资源。"""
        idx: dict[str, str] = {}
        for u, rel in self.url_map.items():
            b = os.path.basename(urlparse(u).path)
            if b:
                idx.setdefault(b, rel)
        self._basename_index = idx

    def rewrite_css_relative(self, text: str, from_dir: str) -> str:
        """把 CSS 的 url('iconfont.woff?t=xxx') 这类相对引用映射到本地资产。"""
        if not text or not getattr(self, "_basename_index", None):
            return text
        idx = self._basename_index
        pat = re.compile(r"url\(\s*(?P<q>['\"]?)(?P<v>[^)]*?)(?P=q)\s*\)", re.I)

        def repl(m: re.Match) -> str:
            v, q = m.group("v"), m.group("q")
            if v.startswith(("http://", "https://", "data:", "blob:", "//")):
                return m.group(0)
            base = os.path.basename(v.split("?")[0].split("#")[0])
            rel = idx.get(base)
            if not rel:
                return m.group(0)
            return f"url({q}{self.rel(rel, from_dir)}{q})"

        return pat.sub(repl, text)

    def rewrite_assets_text(self) -> None:
        """二次改写：把 CSS/JSON/HTML 等文本资源内部引用的 URL 也改成本地路径。"""
        self.build_basename_index()
        count = 0
        for rel in list(self.text_cache):
            ext = os.path.splitext(rel)[1].lower()
            if ext not in REWRITABLE_EXT:
                continue
            p = self.out / rel
            try:
                old = p.read_text(encoding="utf-8", errors="ignore")
            except OSError:
                continue
            from_dir = os.path.dirname(rel)
            new = self.rewrite(old, from_dir)
            if ext == ".css":
                new = self.rewrite_css_relative(new, from_dir)
            if new != old:
                p.write_text(new, encoding="utf-8", errors="ignore")
                self.text_cache[rel] = new
                count += 1
        log(f"二次改写 {count} 个文本资源内的 URL")

    # ---------------- MHTML / 原始页面重建

    def save_mhtml(self, page) -> str:
        try:
            cdp = self.ctx.new_cdp_session(page)
            data = cdp.send("Page.captureSnapshot", {"format": "mhtml"})
            (self.out / "page.mhtml").write_text(data["data"], encoding="utf-8", errors="ignore")
            return "page.mhtml"
        except Exception as e:
            log(f"  ! MHTML 备份失败: {str(e)[:100]}")
            return ""

    def save_original(self, page) -> str:
        """尽力而为：保留 JS 的本地化版本，目录结构与快照一致。"""
        try:
            html = self.rewrite_image_refs(
                self.fix_base(self.rewrite(page.content(), "original")), "original")
            frames = {}
            for i, f in enumerate([x for x in page.frames if x != page.main_frame], 1):
                try:
                    name = f"original_frame{i}.html"
                    fh = self.rewrite_image_refs(
                        self.fix_base(self.rewrite(f.content(), "original")), "original")
                    (self.original_dir / name).write_text(fh, encoding="utf-8", errors="ignore")
                    frames[f.url] = name
                except Exception:
                    pass
            for b, n in zip(re.findall(r"(?:src|data-src)=[\"'](blob:[^\"']+)[\"']", html, re.I),
                            frames.values()):
                html = html.replace(b, n)
            (self.original_dir / "index.html").write_text(html, encoding="utf-8", errors="ignore")
            return "original/index.html"
        except Exception as e:
            log(f"  ! 原始页重建失败: {str(e)[:100]}")
            return ""

    # ---------------- 查看器 / 清单

    def write_viewer(self, mhtml: str, original: str) -> None:
        states_json = json.dumps(self.states, ensure_ascii=False)
        meta = {
            "source": self.args.url, "created": f"{datetime.now():%Y-%m-%d %H:%M:%S}",
            "assets": self.stats["assets"], "responses": self.stats["responses"],
            "fetched": self.stats["fetched"], "bytes": self.stats["bytes"],
            "states": len(self.states), "mhtml": mhtml, "original": original,
        }
        (self.out / "manifest.json").write_text(
            json.dumps({"meta": meta, "urls": self.url_map, "assets": self.asset_meta,
                        "states": self.states}, ensure_ascii=False, indent=1),
            encoding="utf-8")
        html = VIEWER_TPL.replace("__STATES__", states_json) \
                         .replace("__META__", json.dumps(meta, ensure_ascii=False)) \
                         .replace("__KEYMAP__", json.dumps(self.key_state, ensure_ascii=False))
        (self.out / "index.html").write_text(html, encoding="utf-8")
        (self.out / "README.txt").write_text(
            f"离线归档说明\n{'='*50}\n源地址: {meta['source']}\n抓取时间: {meta['created']}\n"
            f"状态数: {meta['states']}   资源数: {meta['assets']}   "
            f"总大小: {meta['bytes']/1024/1024:.1f} MB\n\n"
            "★ 双击 index.html 打开本地查看器（推荐）。\n"
            "  左侧列表、或直接点快照内原本的左侧目录 / tab，都能切换状态。\n"
            "  右侧可切换「渲染快照 / 全页截图」两种视图。\n"
            "★ 只想用单个文件：双击 standalone.html（内嵌全部截图，可切换、无需其它文件）。\n"
            "★ page.mhtml 只是 Chrome 的静态单页备份：MHTML 不执行脚本，也不含其它状态，\n"
            "  点里面的 tab 不会切换，请勿把它当作可交互版本使用。\n\n"
            "全部为相对路径，无需联网、无需启动服务器。\n\n"
            "目录：states/ 各状态 HTML 快照；shots/ 全页截图；assets/ 全部资源；\n"
            "      original/ 原始页重建版；manifest.json URL→本地文件映射。\n",
            encoding="utf-8")

    def write_standalone(self) -> str:
        """生成自包含单文件查看器：把全部全页截图内嵌为 data URI，左侧目录点切换。

        MHTML 天生不执行脚本、且只含一个状态；这个文件是「单文件但可切换」的替代方案，
        双击即可打开，不需要 assets/ 等任何其它文件。
        """
        import base64
        shots: list[str | None] = []
        for s in self.states:
            if not s["shot"] or not (self.out / s["shot"]).is_file():
                shots.append(None)
                continue
            try:
                b = (self.out / s["shot"]).read_bytes()
                shots.append("data:image/png;base64," + base64.b64encode(b).decode("ascii"))
            except OSError:
                shots.append(None)
        labels = [s["label"] for s in self.states]
        def js(o) -> str:
            return json.dumps(o, ensure_ascii=False).replace("</", "<\\/")
        html = STANDALONE_TPL.replace("__SHOTS__", js(shots)) \
                             .replace("__LABELS__", js(labels)) \
                             .replace("__SOURCE__", js(self.args.url))
        (self.out / "standalone.html").write_text(html, encoding="utf-8")
        n = sum(1 for x in shots if x)
        log(f"生成单文件查看器 standalone.html（内嵌 {n} 张全页截图，"
            f"{(self.out / 'standalone.html').stat().st_size/1048576:.1f} MB）")
        return "standalone.html"

    # ---------------- 主流程

    def run(self) -> int:
        a = self.args
        chrome = find_chrome(self.args.chrome)
        self.pw = require_playwright()
        # 会话副本放系统临时目录：不污染归档产物，也不把 cookie 副本留在交付目录里
        # --session-dir 可让多个叶子复用同一份 profile 副本（批量导出时省去反复复制）
        session_dir = (Path(a.session_dir).expanduser().resolve() if getattr(a, "session_dir", "")
                       else Path(tempfile.gettempdir()) /
                       ("save_page_full_" + hashlib.sha1(str(self.out).encode()).hexdigest()[:12]))
        try:
            if a.cdp:
                log(f"连接已有浏览器 {a.cdp}")
                self.browser = self.pw.chromium.connect_over_cdp(a.cdp)
                self.ctx = self.browser.contexts[0]
                self.page = None
                for p in self.ctx.pages:
                    if urlparse(p.url).netloc == urlparse(a.url).netloc:
                        self.page = p
                        break
                if self.page is None:
                    self.page = self.ctx.new_page()
            else:
                src = Path(a.profile).expanduser() if a.profile else find_profile()
                if not src or not src.exists():
                    sys.exit("找不到 Chrome 用户数据目录，请用 --profile 指定，或用 --cdp 连接已打开的浏览器")
                if not session_dir.exists():
                    log(f"复制登录态 profile 副本：{src} -> {session_dir}")
                    clone_profile(src, session_dir, heavy=a.full_profile)
                if not chrome:
                    sys.exit("找不到系统 Chrome，请安装或改用 --cdp")
                log(f"启动 Chrome：{chrome}")
                self.ctx = self.pw.chromium.launch_persistent_context(
                    user_data_dir=str(session_dir), executable_path=chrome,
                    headless=not a.headed,
                    args=["--disable-blink-features=AutomationControlled",
                          "--disable-features=IsolateOrigins,site-per-process"],
                    viewport={"width": a.width, "height": a.height},
                    device_scale_factor=1,
                    ignore_https_errors=True,
                )
                self.page = self.ctx.pages[0] if self.ctx.pages else self.ctx.new_page()

            self.ctx.on("response", self.on_response)
            page = self.page
            page.set_default_timeout(15000)

            log(f"打开 {a.url}")
            page.goto(a.url, wait_until="domcontentloaded", timeout=a.timeout * 1000)
            page.wait_for_timeout(a.load_wait)
            try:
                page.wait_for_load_state("networkidle", timeout=8000)
            except Exception:
                pass
            # 触发懒加载
            try:
                page.evaluate("""async () => {
                    const h = document.body.scrollHeight;
                    for (let y=0; y<=h; y+=600) { window.scrollTo(0,y); await new Promise(r=>setTimeout(r,60)); }
                    window.scrollTo(0,0);
                }""")
                page.wait_for_timeout(600)
            except Exception:
                pass
            log(f"标题: {page.title()[:80]}  已录制 {self.stats['assets']} 个资源")

            # 先枚举打标，让初始快照里的目录节点也带稳定 key，打开即可点击切换
            if not a.no_crawl:
                self.collect_candidates(page)
            log("保存基础状态 000 ...")
            st = self.snapshot(page, "000", "初始页面")
            if st:
                log(f"  初始页面 DOM {st['size']//1024}KB，子框架 {len(st['frames'])} 个")

            if not a.no_crawl:
                self.crawl_states(page, a.url)

            # 补抓（放在状态遍历之后：此时所有页面的 JSON / 清单都已录制）
            if not a.no_fetch:
                self.fetch_missing(page)
            self.build_image_ref_map()
            self.rewrite_assets_text()
            self.rewrite_states()

            mhtml = "" if a.no_mhtml else self.save_mhtml(page)
            original = "" if a.no_original else self.save_original(page)
            self.write_viewer(mhtml, original)
            if not a.no_standalone and any(s["shot"] for s in self.states):
                self.write_standalone()

            log("=" * 62)
            log(f"完成：{self.out}")
            log(f"  状态 {len(self.states)} 个 | 资源 {self.stats['assets']} 个 "
                f"(补抓 {self.stats['fetched']}) | {self.stats['bytes']/1024/1024:.1f} MB")
            log(f"  打开 index.html 查看")
            log("=" * 62)
            return 0
        except KeyboardInterrupt:
            log("已中断，正在保存已有成果 ...")
            try:
                self.rewrite_assets_text()
                self.write_viewer("", "")
            except Exception:
                pass
            return 130
        except Exception as e:
            log(f"出错: {e}")
            traceback.print_exc()
            return 1
        finally:
            try:
                if self.ctx and not a.cdp:
                    self.ctx.close()
                if self.browser and a.cdp:
                    self.browser.close()
            except Exception:
                pass
            try:
                self.pw.stop()
            except Exception:
                pass
            if not a.keep_session and session_dir.exists():
                try:
                    shutil.rmtree(session_dir, ignore_errors=True)
                except Exception:
                    pass
                if session_dir.exists():
                    log(f"提示：临时会话目录未能自动删除，可手动清理 {session_dir}")


# ---------------------------------------------------------------- 查看器模板

VIEWER_TPL = r"""<!DOCTYPE html>
<html lang="zh-CN"><head><meta charset="utf-8">
<title>离线归档查看器</title>
<style>
  :root{--bg:#f6f7f9;--panel:#fff;--line:#e5e7eb;--text:#1f2328;--sub:#6b7280;--acc:#0052d9;--accbg:#e8f0ff}
  *{box-sizing:border-box} html,body{height:100%;margin:0}
  body{font:14px/1.5 -apple-system,BlinkMacSystemFont,"PingFang SC","Microsoft YaHei",sans-serif;background:var(--bg);color:var(--text);display:flex;flex-direction:column}
  header{height:56px;background:var(--panel);border-bottom:1px solid var(--line);display:flex;align-items:center;gap:14px;padding:0 18px;flex-shrink:0}
  header h1{font-size:15px;margin:0;font-weight:600;white-space:nowrap}
  .src{color:var(--sub);font-size:12px;overflow:hidden;text-overflow:ellipsis;white-space:nowrap;flex:1}
  .stat{color:var(--sub);font-size:12px;white-space:nowrap}
  .views{display:flex;gap:4px;background:var(--bg);padding:3px;border-radius:8px}
  .views button{border:0;background:transparent;padding:6px 12px;border-radius:6px;cursor:pointer;font-size:12px;color:var(--sub)}
  .views button.on{background:var(--panel);color:var(--acc);box-shadow:0 1px 3px rgba(0,0,0,.08);font-weight:600}
  main{flex:1;display:flex;min-height:0}
  aside{width:290px;background:var(--panel);border-right:1px solid var(--line);display:flex;flex-direction:column;flex-shrink:0}
  .search{margin:12px;border:1px solid var(--line);border-radius:7px;padding:8px 10px;font-size:13px;outline:0}
  .search:focus{border-color:var(--acc)}
  .list{overflow:auto;flex:1;padding:0 8px 12px}
  .item{padding:9px 10px;border-radius:7px;cursor:pointer;margin-bottom:2px;display:flex;gap:8px;align-items:flex-start}
  .item:hover{background:var(--bg)} .item.on{background:var(--accbg);color:var(--acc)}
  .num{font-size:11px;color:var(--sub);font-variant-numeric:tabular-nums;padding-top:2px;min-width:24px}
  .item.on .num{color:var(--acc)}
  .lbl{font-size:13px;word-break:break-all;flex:1}
  .tag{font-size:10px;color:var(--sub);border:1px solid var(--line);border-radius:4px;padding:0 4px}
  .content{flex:1;min-width:0;display:flex;flex-direction:column}
  .curbar{height:34px;background:var(--panel);border-bottom:1px solid var(--line);display:flex;align-items:center;padding:0 14px;font-size:12px;color:var(--sub);gap:12px;flex-shrink:0}
  .curbar b{color:var(--text);font-size:13px;font-weight:600}
  section{flex:1;min-width:0;position:relative;background:var(--panel)}
  iframe,img.frame{width:100%;height:100%;border:0;display:block;background:#fff}
  img.frame{object-fit:contain;object-position:top center;overflow:auto}
  .empty{position:absolute;inset:0;display:flex;align-items:center;justify-content:center;color:var(--sub);flex-direction:column;gap:8px}
  footer{height:30px;background:var(--panel);border-top:1px solid var(--line);display:flex;align-items:center;padding:0 16px;font-size:11px;color:var(--sub);gap:16px;flex-shrink:0}
</style></head><body>
<header>
  <h1>离线归档</h1>
  <div class="src" id="src"></div>
  <div class="stat" id="stat"></div>
  <div class="views" id="views"></div>
</header>
<main>
  <aside>
    <input class="search" id="search" placeholder="筛选页面 / 菜单 / tab ...">
    <div class="list" id="list"></div>
  </aside>
  <div class="content">
    <div class="curbar" id="curbar"></div>
    <section id="stage"><div class="empty">载入中…</div></section>
  </div>
</main>
<footer><span id="foot"></span><span>可直接点击快照内的左侧目录 / tab 切换</span><span>全部资源已本地化，无需联网</span></footer>
<script>
const STATES = __STATES__;
const META = __META__;
const KEYMAP = __KEYMAP__;
let view = 'snapshot', cur = 0;
const $ = id => document.getElementById(id);
$('src').textContent = META.source;
$('src').title = META.source;
$('stat').textContent = `${META.states} 个状态 · ${META.assets} 个资源 · ${(META.bytes/1048576).toFixed(1)} MB`;
$('foot').textContent = `抓取于 ${META.created} · 网络响应 ${META.responses} · 补抓 ${META.fetched}`;

const VIEWS = [
  ['snapshot','渲染快照'], ['shot','全页截图']
];
$('views').innerHTML = VIEWS.map(v=>`<button data-v="${v[0]}">${v[1]}</button>`).join('');
$('views').onclick = e => { const b=e.target.closest('button'); if(!b) return;
  view=b.dataset.v; document.querySelectorAll('#views button').forEach(x=>x.classList.toggle('on',x===b)); render(); };

function renderList(q=''){
  $('list').innerHTML = STATES.map((s,i)=>{
    const t=(s.label||'');
    if(q && !t.toLowerCase().includes(q.toLowerCase()) && !String(i).includes(q)) return '';
    return `<div class="item ${i===cur?'on':''}" data-i="${i}"><span class="num">${String(i).padStart(3,'0')}</span>
      <span class="lbl">${t.replace(/&/g,'&amp;').replace(/</g,'&lt;')}</span>
      ${s.shot?'<span class="tag">图</span>':''}</div>`;
  }).join('');
}
$('list').onclick = e => { const it=e.target.closest('.item'); if(!it) return;
  cur=+it.dataset.i; renderList($('search').value); render(); };
$('search').oninput = e => renderList(e.target.value);

function esc(t){ return (t||'').replace(/&/g,'&amp;').replace(/</g,'&lt;').replace(/>/g,'&gt;'); }
function render(){
  const s = STATES[cur]; const st=$('stage');
  if(!s){ st.innerHTML='<div class="empty">无状态</div>'; return; }
  const vn=(VIEWS.find(v=>v[0]===view)||['',''])[1];
  $('curbar').innerHTML = `<b>${String(cur).padStart(3,'0')} · ${esc(s.label)}</b><span>视图：${vn}</span>`
    + (s.frame_title && s.frame_title !== s.label ? `<span>原型页：${esc(s.frame_title)}</span>` : '');
  let url='';
  if(view==='snapshot') url=s.html;
  else if(view==='shot') url=s.shot;
  if(!url){ st.innerHTML='<div class="empty">该视图暂无内容</div>'; return; }
  if(view==='shot') st.innerHTML=`<img class="frame" src="${url}" alt="全页截图">`;
  else st.innerHTML=`<iframe src="${url}" sandbox="allow-same-origin allow-scripts allow-popups" title="页面快照"></iframe>`;
}

// 快照 HTML 内注入的轻量脚本会把被点击目录节点的 data-arch-key 发上来，
// 这里换成对应状态，实现「点页面内原本的左侧 tab 就能切换」。
function findByText(t){
  if(!t) return -1;
  let i = STATES.findIndex(s => s.label === t);
  if(i >= 0) return i;
  // 目录节点有时带计数 / 版本后缀，做一次包含匹配兜底
  return STATES.findIndex(s => s.label && (s.label.startsWith(t) || t.startsWith(s.label)));
}
window.addEventListener('message', function(e){
  const d = e.data || {}, k = d.__arch_switch;
  let i = (k && (k in KEYMAP)) ? KEYMAP[k] : findByText(d.__arch_text);
  if(i === undefined || i < 0) return;
  if(i === cur && view === 'snapshot') return;
  view = 'snapshot';
  document.querySelectorAll('#views button').forEach(b=>b.classList.toggle('on', b.dataset.v==='snapshot'));
  cur = i;
  renderList($('search').value);
  render();
});
renderList();
document.querySelector('#views button').classList.add('on');
render();
</script></body></html>
"""


# ---------------------------------------------------------------- 单文件模板

STANDALONE_TPL = r"""<!DOCTYPE html>
<html lang="zh-CN"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<title>离线归档 · 单文件版</title>
<style>
:root{--bg:#f6f7f9;--panel:#fff;--line:#e5e7eb;--fg:#1f2329;--sub:#8a9099;--accent:#2b5cff}
*{box-sizing:border-box}
html,body{height:100%;margin:0}
body{font:13px/1.5 -apple-system,BlinkMacSystemFont,"PingFang SC","Microsoft YaHei",sans-serif;color:var(--fg);background:var(--bg);display:flex;flex-direction:column}
header{height:56px;background:var(--panel);border-bottom:1px solid var(--line);display:flex;align-items:center;gap:16px;padding:0 18px;flex-shrink:0}
h1{font-size:15px;margin:0;font-weight:600}
.src{color:var(--sub);font-size:11px;overflow:hidden;text-overflow:ellipsis;white-space:nowrap;max-width:46vw}
.stat{margin-left:auto;color:var(--sub);font-size:11px;white-space:nowrap}
main{flex:1;display:flex;min-height:0}
aside{width:268px;background:var(--panel);border-right:1px solid var(--line);display:flex;flex-direction:column;flex-shrink:0}
.search{margin:10px;border:1px solid var(--line);border-radius:6px;padding:7px 10px;font-size:12px;outline:none}
.search:focus{border-color:var(--accent)}
.list{flex:1;overflow:auto;padding:0 6px 10px}
.item{display:flex;gap:8px;align-items:center;padding:7px 9px;border-radius:6px;cursor:pointer;white-space:nowrap;overflow:hidden}
.item:hover{background:#f2f4f8}
.item.on{background:#eaf0ff;color:var(--accent);font-weight:600}
.num{color:var(--sub);font-size:11px;font-variant-numeric:tabular-nums}
.item.on .num{color:var(--accent)}
.lbl{overflow:hidden;text-overflow:ellipsis}
.content{flex:1;display:flex;flex-direction:column;min-width:0}
.curbar{height:34px;background:var(--panel);border-bottom:1px solid var(--line);display:flex;align-items:center;gap:14px;padding:0 16px;font-size:12px;flex-shrink:0}
.curbar span{color:var(--sub)}
#stage{flex:1;overflow:auto;background:#fff;display:flex;align-items:flex-start;justify-content:center}
#pic{display:block;max-width:100%;height:auto}
.empty{color:var(--sub);margin:auto}
footer{height:28px;background:var(--panel);border-top:1px solid var(--line);display:flex;align-items:center;padding:0 16px;font-size:11px;color:var(--sub);gap:16px;flex-shrink:0}
</style></head><body>
<header><h1>离线归档 · 单文件版</h1><div class="src" id="src"></div><div class="stat" id="stat"></div></header>
<main>
<aside><input class="search" id="q" placeholder="筛选页面 / 菜单 / tab ..."><div class="list" id="list"></div></aside>
<div class="content"><div class="curbar" id="curbar"></div><section id="stage"><div class="empty">载入中…</div></section></div>
</main>
<footer><span>单文件自包含，无需联网 / 无需其它文件</span><span>↑ ↓ 键切换</span></footer>
<script>
const SHOTS=__SHOTS__, LABELS=__LABELS__;
let cur=0;
const $=id=>document.getElementById(id);
$('src').textContent=__SOURCE__;
$('stat').textContent=LABELS.length+' 个状态 · '+SHOTS.filter(Boolean).length+' 张全页截图';
function esc(t){return (t||'').replace(/&/g,'&amp;').replace(/</g,'&lt;').replace(/>/g,'&gt;');}
function renderList(q=''){
  $('list').innerHTML=LABELS.map((t,i)=>{
    if(q && !t.toLowerCase().includes(q.toLowerCase()) && !String(i).includes(q)) return '';
    return '<div class="item '+(i===cur?'on':'')+'" data-i="'+i+'"><span class="num">'+String(i).padStart(3,'0')+'</span><span class="lbl">'+esc(t)+'</span>'+(SHOTS[i]?'':'<span class="num">无图</span>')+'</div>';
  }).join('');
}
function render(){
  const s=SHOTS[cur], st=$('stage');
  $('curbar').innerHTML='<b>'+String(cur).padStart(3,'0')+' · '+esc(LABELS[cur])+'</b><span>全页截图</span>';
  if(!s){st.innerHTML='<div class="empty">该状态没有截图</div>';return;}
  st.innerHTML='<img id="pic" alt="全页截图">';
  $('pic').src=s;
}
$('list').onclick=e=>{const it=e.target.closest('.item');if(!it)return;cur=+it.dataset.i;renderList($('q').value);render();};
$('q').oninput=e=>renderList(e.target.value);
document.addEventListener('keydown',e=>{
  if(e.target.tagName==='INPUT')return;
  if(e.key==='ArrowDown'||e.key==='ArrowUp'){
    e.preventDefault();
    cur=Math.max(0,Math.min(LABELS.length-1,cur+(e.key==='ArrowDown'?1:-1)));
    renderList($('q').value);render();
    const el=$('list').querySelector('.item.on'); if(el) el.scrollIntoView({block:'nearest'});
  }
});
renderList();render();
</script></body></html>
"""


# ---------------------------------------------------------------- 设计树 / Board 导出

DESIGN_TREE_JS = r"""async ({base, headers}) => {
  const all=[], queue=[[0,0]], seen=new Set(), errs=[];
  while(queue.length){
    const [pid,lvl]=queue.shift();
    let arr;
    try{
      const r=await fetch(base+(pid?'&parent_id='+pid:''),{headers:headers,credentials:'include'});
      if(!r.ok){errs.push([pid,r.status]);continue;}
      arr=await r.json();
    }catch(e){errs.push([pid,String(e)]);continue;}
    if(!Array.isArray(arr)){errs.push([pid,'not-array']);continue;}
    for(const n of arr){
      n._level=lvl; all.push(n);
      if(n.type==='designs' && n.mode==='node' && !seen.has(String(n.id))){
        seen.add(String(n.id)); queue.push([n.id,lvl+1]);
      }
    }
  }
  return {all,errs};
}"""

FETCH_JSON_JS = r"""async ({url, headers}) => {
  try{ const r=await fetch(url,{headers:headers,credentials:'include'});
       return {ok:r.ok, status:r.status, data: r.ok ? await r.json() : null}; }
  catch(e){ return {ok:false, status:0, data:null, err:String(e)}; }
}"""

API_HEADER_KEYS = ("authorization", "x-team-id", "x-source", "x-requested-with",
                   "x-corp-id", "state-key", "accept")
NODE_TYPES = "type[]=designs&type[]=prototypes&type[]=boards&type[]=files"


def is_board_url(url: str) -> bool:
    return bool(re.search(r"/app/design/\d+/board(?:\?|/|$)", url))


def prototype_url(node_id) -> str:
    return f"https://codesign.qq.com/app/prototype/{node_id}/detail"


def board_url(node_id) -> str:
    return f"https://codesign.qq.com/app/design/{node_id}/board"


def node_kind(n: dict) -> str:
    """CoDesign /api/nodes 的节点分类。

    文件夹: type=designs, mode=node；原型: model=prototype（type=axure/prototypes）；
    设计稿: model=design, morph_type=designs（type 字段为空）。
    """
    if n.get("type") == "designs" and n.get("mode") == "node":
        return "folder"
    if (n.get("model") == "prototype" or n.get("morph_type") == "prototypes"
            or n.get("type") in ("axure", "prototypes")):
        return "prototype"
    if n.get("model") == "design" or n.get("morph_type") == "designs":
        return "board"
    return "other"


def path_names(n: dict) -> list[str]:
    """display_path 是 [{'id','name'}, ...]，最后一项是节点自己。"""
    dp = n.get("display_path") or []
    if isinstance(dp, list) and dp and isinstance(dp[0], dict):
        return [safe_name(str(p.get("name") or "")) for p in dp if p.get("name")]
    return [safe_name(str(n.get("name") or "未命名"))]


def nodes_api_base(team_id: str, parent_id=None) -> str:
    u = (f"/api/nodes?include=creator%3Bupdater&team_id={team_id}"
         f"&{NODE_TYPES}&with_sample=true")
    return u + (f"&parent_id={parent_id}" if parent_id else "")


def build_links(nodes: list[dict], source: str, team_id: str) -> dict:
    links, stats = [], {"nodes": len(nodes), "folders": 0, "prototypes": 0,
                        "boards": 0, "others": 0, "max_level": 0}
    for n in nodes:
        kind = node_kind(n)
        stats["max_level"] = max(stats["max_level"], int(n.get("_level") or n.get("level") or 0))
        if kind == "folder":
            stats["folders"] += 1
            continue
        if kind not in ("prototype", "board"):
            stats["others"] += 1
            continue
        stats["prototypes" if kind == "prototype" else "boards"] += 1
        names = path_names(n)
        links.append({
            "id": str(n.get("id")),
            "name": str(n.get("name") or "未命名"),
            "type": kind,
            "url": prototype_url(n["id"]) if kind == "prototype" else board_url(n["id"]),
            "dir": "/".join(names),
            "path": [str(x.get("name")) for x in (n.get("display_path") or []) if isinstance(x, dict)],
            "level": n.get("level"),
            "updated_at": n.get("updated_at"),
            "pages_count": n.get("pages_count"),
        })
    return {"source": source, "team_id": str(team_id),
            "created": f"{datetime.now():%Y-%m-%d %H:%M:%S}",
            "stats": stats, "links": links}


BOARD_VIEWER_TPL = r"""<!DOCTYPE html>
<html lang="zh-CN"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<title>__TITLE__ · 设计稿离线归档</title>
<style>
:root{--bg:#f6f7f9;--panel:#fff;--line:#e5e7eb;--fg:#1f2329;--sub:#8a9099;--accent:#2b5cff}
*{box-sizing:border-box}html,body{height:100%;margin:0}
body{font:13px/1.5 -apple-system,BlinkMacSystemFont,"PingFang SC","Microsoft YaHei",sans-serif;color:var(--fg);background:var(--bg);display:flex;flex-direction:column}
header{height:56px;background:var(--panel);border-bottom:1px solid var(--line);display:flex;align-items:center;gap:14px;padding:0 18px;flex-shrink:0}
h1{font-size:15px;margin:0;font-weight:600;white-space:nowrap;overflow:hidden;text-overflow:ellipsis;max-width:38vw}
.stat{color:var(--sub);font-size:11px;white-space:nowrap}
.tools{margin-left:auto;display:flex;align-items:center;gap:6px}
button{border:1px solid var(--line);background:#fff;border-radius:6px;padding:5px 10px;cursor:pointer;font-size:12px;color:var(--fg)}
button:hover{border-color:var(--accent);color:var(--accent)}
#pct{font-size:11px;color:var(--sub);min-width:42px;text-align:center}
main{flex:1;display:flex;min-height:0}
aside{width:280px;background:var(--panel);border-right:1px solid var(--line);display:flex;flex-direction:column;flex-shrink:0}
.search{margin:10px;border:1px solid var(--line);border-radius:6px;padding:7px 10px;font-size:12px;outline:none}
.search:focus{border-color:var(--accent)}
.list{flex:1;overflow:auto;padding:0 6px 10px}
.item{display:flex;gap:8px;align-items:center;padding:8px 9px;border-radius:6px;cursor:pointer;white-space:nowrap;overflow:hidden}
.item:hover{background:#f2f4f8}.item.on{background:#eaf0ff;color:var(--accent);font-weight:600}
.num{color:var(--sub);font-size:11px;font-variant-numeric:tabular-nums}
.item.on .num{color:var(--accent)}.lbl{overflow:hidden;text-overflow:ellipsis}
.dim{margin-left:auto;color:var(--sub);font-size:10px;font-weight:400}
.content{flex:1;display:flex;flex-direction:column;min-width:0}
.curbar{height:34px;background:var(--panel);border-bottom:1px solid var(--line);display:flex;align-items:center;gap:14px;padding:0 16px;font-size:12px;flex-shrink:0}
.curbar span{color:var(--sub)}
#stage{flex:1;overflow:auto;background:#e9ebef;display:flex;align-items:flex-start;justify-content:center;padding:20px}
#pic{display:block;background:#fff;box-shadow:0 2px 14px rgba(0,0,0,.12);transform-origin:top center}
.empty{color:var(--sub);margin:auto}
footer{height:28px;background:var(--panel);border-top:1px solid var(--line);display:flex;align-items:center;padding:0 16px;font-size:11px;color:var(--sub);gap:16px;flex-shrink:0}
</style></head><body>
<header><h1>__TITLE__</h1><div class="stat" id="stat"></div>
<div class="tools"><button id="fit">适应宽度</button><button id="zo">−</button><span id="pct">100%</span><button id="zi">＋</button><button id="orig">原始大小</button></div></header>
<main><aside><input class="search" id="q" placeholder="筛选画板 ..."><div class="list" id="list"></div></aside>
<div class="content"><div class="curbar" id="curbar"></div><section id="stage"><div class="empty">载入中…</div></section></div></main>
<footer><span>设计稿已离线导出，无需联网</span><span>↑ ↓ 键切换画板</span></footer>
<script>
const SCREENS=__SCREENS__;
let cur=0, zoom=0;
const $=id=>document.getElementById(id);
$('stat').textContent=SCREENS.length+' 个画板';
function esc(t){return (t||'').replace(/&/g,'&amp;').replace(/</g,'&lt;').replace(/>/g,'&gt;');}
function renderList(q=''){
  $('list').innerHTML=SCREENS.map((s,i)=>{
    if(q && !s.name.toLowerCase().includes(q.toLowerCase())) return '';
    return '<div class="item '+(i===cur?'on':'')+'" data-i="'+i+'"><span class="num">'+String(i+1).padStart(3,'0')+'</span><span class="lbl">'+esc(s.name)+'</span><span class="dim">'+s.w+'×'+s.h+'</span></div>';
  }).join('');
}
function applyZoom(){
  const s=SCREENS[cur], im=$('pic');
  if(!im||!s) return;
  if(zoom===0){ im.style.width='100%'; }
  else if(zoom===-1){ im.style.width=Math.min(s.w,$('stage').clientWidth-40)+'px'; }
  else { im.style.width=Math.round(s.w*zoom)+'px'; }
  $('pct').textContent = zoom===0?'适应':(zoom===-1?'原图':Math.round((im.offsetWidth/s.w)*100)+'%');
}
function render(){
  const s=SCREENS[cur]; if(!s){$('stage').innerHTML='<div class="empty">无画板</div>';return;}
  $('curbar').innerHTML='<b>'+String(cur+1).padStart(3,'0')+' · '+esc(s.name)+'</b><span>'+s.w+'×'+s.h+'</span>';
  $('stage').innerHTML='<img id="pic" alt="'+esc(s.name)+'">';
  $('pic').src=s.img; $('pic').onload=applyZoom;
  applyZoom();
}
$('list').onclick=e=>{const it=e.target.closest('.item');if(!it)return;cur=+it.dataset.i;renderList($('q').value);render();};
$('q').oninput=e=>renderList(e.target.value);
$('fit').onclick=()=>{zoom=0;applyZoom();};
$('orig').onclick=()=>{zoom=-1;applyZoom();};
$('zi').onclick=()=>{zoom=zoom<=0?0.25:Math.min(4,zoom+0.25);applyZoom();};
$('zo').onclick=()=>{zoom=zoom<=0?0.75:Math.max(0.1,zoom-0.25);applyZoom();};
document.addEventListener('keydown',e=>{
  if(e.target.tagName==='INPUT')return;
  if(e.key==='ArrowDown'||e.key==='ArrowUp'){
    e.preventDefault(); cur=Math.max(0,Math.min(SCREENS.length-1,cur+(e.key==='ArrowDown'?1:-1)));
    renderList($('q').value);render();
    const el=$('list').querySelector('.item.on'); if(el)el.scrollIntoView({block:'nearest'});
  }
});
renderList();render();
</script></body></html>
"""


class BoardExporter:
    """导出 CoDesign 设计稿（board）：画布是 canvas，DOM 快照没有图片，
    改从 /api/designs/<id>/screens 拿画板清单，下载每张原图并生成离线查看器。
    """

    def __init__(self, args, out: Path):
        self.args = args
        self.out = out
        self.out.mkdir(parents=True, exist_ok=True)

    def run(self) -> int:
        a = self.args
        m = re.search(r"/app/design/(\d+)/board", a.url)
        if not m:
            log("  ! 无法从 URL 解析 design id")
            return 1
        did = m.group(1)
        chrome = find_chrome(self.args.chrome)
        pw = require_playwright()
        session_dir = (Path(a.session_dir).expanduser().resolve() if getattr(a, "session_dir", "")
                       else Path(tempfile.gettempdir()) /
                       ("save_page_full_" + hashlib.sha1(str(self.out).encode()).hexdigest()[:12]))
        ctx = None
        try:
            if not a.cdp:
                src = Path(a.profile).expanduser() if a.profile else find_profile()
                if not src or not src.exists():
                    sys.exit("找不到 Chrome 用户数据目录，请用 --profile 指定")
                if not session_dir.exists():
                    log(f"复制登录态 profile 副本：{src} -> {session_dir}")
                    clone_profile(src, session_dir, heavy=a.full_profile)
                ctx = pw.chromium.launch_persistent_context(
                    user_data_dir=str(session_dir), executable_path=chrome, headless=not a.headed,
                    args=["--disable-blink-features=AutomationControlled"],
                    viewport={"width": a.width, "height": a.height}, ignore_https_errors=True)
            else:
                br = pw.chromium.connect_over_cdp(a.cdp)
                ctx = br.contexts[0]
            page = ctx.pages[0] if ctx.pages else ctx.new_page()
            headers: dict = {}
            page.on("request", lambda r: headers.update(
                {k: v for k, v in r.headers.items() if k in API_HEADER_KEYS})
                if "/api/" in r.url and "codesign.qq.com" in r.url else None)
            log(f"打开设计稿 {a.url}")
            page.goto(a.url, wait_until="domcontentloaded", timeout=a.timeout * 1000)
            page.wait_for_timeout(max(a.load_wait, 4000))
            hdr = {k: v for k, v in headers.items() if k in API_HEADER_KEYS}
            api = (f"/api/designs/{did}/screens?design_id={did}"
                   f"&per_page=100&total=1000&page=1")
            res = page.evaluate(FETCH_JSON_JS, {"url": api, "headers": hdr})
            data = res.get("data") if res.get("ok") else None
            screens = data.get("data", []) if isinstance(data, dict) else (data or [])
            if not screens:
                log(f"  ! 未取到画板清单（status={res.get('status')}）")
                return 1
            log(f"  画板 {len(screens)} 个，开始下载原图")
            assets = self.out / "assets" / "screens"
            meta_dir = self.out / "assets" / "meta"
            assets.mkdir(parents=True, exist_ok=True)
            meta_dir.mkdir(parents=True, exist_ok=True)
            items = []
            for i, s in enumerate(screens, 1):
                name = str(s.get("name") or f"画板{i}")
                cdn = s.get("cdn_host") or "https://cdn4.codesign.qq.com"
                op = s.get("original_path") or ""
                img_url = urljoin(cdn.rstrip("/") + "/", op.lstrip("/")) if op else ""
                if not img_url:
                    img_url = (s.get("image") or {}).get("url") or ""
                rel = ""
                for cand in (img_url, (s.get("image") or {}).get("url"),
                             s.get("cover_url"), s.get("fallback_cover_url")):
                    if not cand:
                        continue
                    try:
                        # cdn4.codesign.qq.com 要求 Referer，否则 403
                        r = ctx.request.get(cand, timeout=30000,
                                            headers={"Referer": "https://codesign.qq.com/",
                                                     "User-Agent": UA})
                        if r.status < 400 and len(r.body()) > 100:
                            rel = f"assets/screens/{i:03d}_{safe_name(name, 40)}.png"
                            (self.out / rel).write_bytes(r.body())
                            break
                    except Exception:
                        continue
                # 标注 / 切片元数据（有则补，不阻断主流程）
                for key, u in (("meta", s.get("meta_url")), ("slices", s.get("slices_url"))):
                    if not u or key == "slices" and not s.get("slices_count"):
                        continue
                    try:
                        r = ctx.request.get(u, timeout=15000,
                                            headers={"Referer": "https://codesign.qq.com/",
                                                     "User-Agent": UA})
                        if r.status < 400:
                            (meta_dir / f"{i:03d}_{key}.json").write_bytes(r.body())
                    except Exception:
                        pass
                items.append({"name": name, "w": int(s.get("width") or 0),
                              "h": int(s.get("height") or 0), "img": rel,
                              "id": str(s.get("id")), "cover": s.get("cover_path")})
                if i % 10 == 0:
                    log(f"    已处理 {i}/{len(screens)}")
            ok = sum(1 for x in items if x["img"])
            title = page.title().split(" - ")[0] or str(did)
            html = BOARD_VIEWER_TPL.replace("__SCREENS__", json.dumps(items, ensure_ascii=False)) \
                                   .replace("__TITLE__", html_escape(title))
            (self.out / "index.html").write_text(html, encoding="utf-8")
            (self.out / "manifest.json").write_text(json.dumps(
                {"type": "board", "design_id": did, "source": a.url, "title": title,
                 "screens": items, "downloaded": ok}, ensure_ascii=False, indent=1), encoding="utf-8")
            (self.out / "README.txt").write_text(
                f"设计稿离线归档：{title}\n{'='*50}\n源地址: {a.url}\n"
                f"画板 {len(items)} 个，原图落地 {ok} 张。\n"
                "双击 index.html 打开查看器：左侧切换画板，右侧可缩放/适应宽度。\n"
                "assets/screens/ 为各画板原图，assets/meta/ 为标注与切片数据。\n", encoding="utf-8")
            log(f"  完成：{ok}/{len(items)} 张原图 -> {self.out}")
            return 0
        except Exception as e:
            log(f"  ! board 导出失败: {e}")
            traceback.print_exc()
            return 1
        finally:
            try:
                if ctx:
                    ctx.close()
            except Exception:
                pass
            try:
                pw.stop()
            except Exception:
                pass


def html_escape(s: str) -> str:
    return (str(s).replace("&", "&amp;").replace("<", "&lt;")
            .replace(">", "&gt;").replace('"', "&quot;"))


class DesignTreeRunner:
    """遍历 CoDesign 团队设计树 -> 结构化链接清单 -> 按线上目录层级导出。

    links.json 的生成（generate_links / crawl）与消费（run）全部内建在本类中，
    不依赖任何外部探针脚本；生成阶段同时写出 tree.json 原始节点快照与 README.md。
    """

    def __init__(self, args, out: Path):
        self.args = args
        self.out = out
        self.nodes: list[dict] = []
        self.out.mkdir(parents=True, exist_ok=True)

    def links_path(self) -> Path:
        if self.args.links_file:
            p = Path(self.args.links_file).expanduser()
            return p.resolve() if p.is_absolute() else (Path.cwd() / p).resolve()
        return self.out / "links.json"

    # ------------------------------------------------ 阶段一：生成 links.json
    def generate_links(self) -> dict | None:
        """爬树 -> build_links -> 落地 links.json / tree.json / README.md。"""
        doc = self.crawl()
        if doc is None:
            return None
        p = self.links_path()
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(json.dumps(doc, ensure_ascii=False, indent=1), encoding="utf-8")
        # 原始节点快照：便于离线复盘、更换分类规则后重建清单，无需重新登录
        (self.out / "tree.json").write_text(json.dumps(
            {"source": doc["source"], "team_id": doc["team_id"],
             "created": doc["created"], "stats": doc["stats"], "nodes": self.nodes},
            ensure_ascii=False, indent=1), encoding="utf-8")
        self.write_readme(doc)
        st = doc["stats"]
        log(f"节点 {st['nodes']} 个（文件夹 {st['folders']}，原型 {st['prototypes']}，"
            f"设计稿 {st['boards']}，其它 {st['others']}），最大层级 {st['max_level']}")
        log(f"叶子链接 {len(doc['links'])} 条 -> {p}")
        log(f"原始节点快照 -> {self.out / 'tree.json'}；说明文档 -> {self.out / 'README.md'}")
        return doc

    def load_links(self) -> dict | None:
        p = Path(self.args.from_links).expanduser().resolve()
        if not p.is_file():
            sys.exit(f"找不到清单文件：{p}")
        try:
            doc = json.loads(p.read_text(encoding="utf-8"))
            if not isinstance(doc.get("links"), list):
                raise ValueError("缺少 links 数组")
        except Exception as e:
            sys.exit(f"清单文件无法解析：{p}（{e}）")
        log(f"读取清单：{p}（{len(doc['links'])} 条链接）")
        return doc

    def write_readme(self, doc: dict) -> None:
        """输出目录的说明文档由脚本自动生成（不再需要手工编写）。"""
        st, n = doc["stats"], len(doc["links"])
        src, team = doc["source"], doc["team_id"]
        txt = f"""# CoDesign 设计树 · 链接清单与离线导出说明

- 入口：`{src}`
- team_id：`{team}`
- 生成时间：{doc['created']}
- 生成工具：`save_page_full.py v{__version__}`（`--design-tree` 内建流程）

## 一、links.json

{n} 条叶子链接，来自 {st['nodes']} 个节点：{st['folders']} 个文件夹、
{st['prototypes']} 个原型、{st['boards']} 个设计稿，最大层级 {st['max_level']}。

每条链接字段：

| 字段 | 含义 |
| --- | --- |
| `id` | 节点 ID |
| `name` | 线上显示名 |
| `type` | `prototype`（原型）或 `board`（设计稿） |
| `url` | 可直接打开的线上地址 |
| `dir` | 本地相对目录（与线上 `display_path` 一致，非法字符已替换） |
| `path` | 线上目录名数组 |
| `level` / `updated_at` / `pages_count` | 线上元信息 |

URL 形态：

- 原型 detail：`https://codesign.qq.com/app/prototype/<id>/detail`
- 设计稿 board：`https://codesign.qq.com/app/design/<id>/board`

## 二、目录结构

按节点 `display_path` 的层级落盘，与 CoDesign 项目树一致。
文件名里的非法字符会被替换；同一文件夹下同名原型与设计稿会加
`_prototype` / `_board` 后缀避免覆盖。
每个叶子目录内含 `index.html` + `assets/`（原型另有 `states/` `shots/` `manifest.json`）。

## 三、常用命令

```bash
# 只重新生成清单（内建爬树）
python3 save_page_full.py --design-tree '<入口URL>' --out ./tree
# 爬树 + 生成清单 + 全量导出，一条命令完成
python3 save_page_full.py --design-tree '<入口URL>' --out ./tree --export-all
# 小规模验证：只导出前 N 个
python3 save_page_full.py --design-tree '<入口URL>' --export 2 --only-type board
# 按已有清单导出 / 先刷新清单再导出 / 断点续跑
python3 save_page_full.py --from-links ./tree/links.json --export-all
python3 save_page_full.py --from-links ./tree/links.json --refresh-links --export 2
python3 save_page_full.py --from-links ./tree/links.json --export-all --skip-existing
# 单个链接直接导出（自动识别 detail / board）
python3 save_page_full.py 'https://codesign.qq.com/app/design/<id>/board' --out <目录>
```

常用参数：`--only-type prototype|board`、`--export N`、`--no-shots`、`--no-mhtml`、
`--session-dir <目录>`（复用同一份登录态副本，批量导出更快）。

## 四、board 导出说明

设计稿页面用 canvas 渲染，DOM 快照里没有图片；脚本改从
`/api/designs/<id>/screens` 取画板清单，下载每张原图（带 Referer 头），
生成 `index.html` 查看器：左侧切换画板、右侧缩放 / 适应宽度，
另有标注与切片 JSON 落在 `assets/meta/`。

## 五、其它产物

- `tree.json`：本次爬取的全部原始节点（含 `display_path`），可用于离线重建清单。
- `links.json`：结构化叶子清单，也是 `--from-links` 的输入。
- 各叶子目录：离线可浏览的 `index.html` 及其资源。

全部内容为相对路径，双击 `index.html` 即可，无需联网、无需启动服务器。
"""
        (self.out / "README.md").write_text(txt, encoding="utf-8")

    # ------------------------------------------------ 阶段二：按清单导出
    def run(self) -> int:
        a = self.args
        # --from-links X --refresh-links：入口未显式给出时，复用清单里记录的 source
        if a.refresh_links and a.from_links and not a.design_tree:
            a.design_tree = clean_url((self.load_links() or {}).get("source", ""))
        if a.design_tree and (not a.from_links or a.refresh_links):
            doc = self.generate_links()
            if doc is None:
                return 1
        elif a.from_links:
            doc = self.load_links()
        else:
            sys.exit("请用 --design-tree 指定入口，或用 --from-links 指定清单")
        if a.links_only:
            log("--links-only：仅生成清单，未导出")
            return 0
        links = doc["links"]
        if a.only_type:
            links = [x for x in links if x["type"] == a.only_type]
        limit = len(links) if a.export_all else max(0, a.export)
        todo = links[:limit]
        if not todo:
            log("仅生成清单，未导出（用 --export N / --export-all 触发导出）")
            return 0
        log(f"开始导出 {len(todo)} 个叶子（清单共 {len(links)} 条）")
        ok = fail = skipped = 0
        a2 = argparse.Namespace(**vars(a))
        for i, lk in enumerate(todo, 1):
            parts = [safe_name(x) for x in lk["dir"].split("/")]
            target = self.out / Path(*parts)
            if a.skip_existing and (target / "index.html").exists():
                skipped += 1
                log(f"[{i}/{len(todo)}] 跳过已存在 {lk['dir']}")
                continue
            # 同一文件夹下可能存在同名的原型与设计稿（线上允许同名），用类型后缀避免互相覆盖
            if (target / "index.html").exists():
                parts[-1] = f"{parts[-1]}_{lk['type']}"
                target = self.out / Path(*parts)
                log(f"  · 同名目录冲突，改用 {lk['dir']}_{lk['type']}")
            log(f"[{i}/{len(todo)}] {lk['type']:<9} {lk['dir']}")
            a2.url = clean_url(lk["url"])
            a2.keep_session = True          # 共享会话副本，最后由本类统一清理
            if not a2.session_dir:
                a2.session_dir = str(Path(tempfile.gettempdir()) /
                                     ("save_page_full_" + hashlib.sha1(str(self.out).encode()).hexdigest()[:12]))
            try:
                rc = (BoardExporter(a2, target).run() if lk["type"] == "board"
                      else Archiver(a2, target).run())
                if rc == 0:
                    ok += 1
                else:
                    fail += 1
            except Exception as e:
                fail += 1
                log(f"  ! 导出异常 {str(e)[:100]}")
        # 只清理由本轮自动创建的共享会话；用户显式 --session-dir 的目录交由用户管理
        if not a.keep_session and not a.session_dir:
            shutil.rmtree(a2.session_dir, ignore_errors=True)
        log(f"导出完成：成功 {ok}，失败 {fail}，跳过 {skipped}")
        return 0 if fail == 0 else 1

    # ------------------------------------------------ 爬树内核
    def crawl(self) -> dict | None:
        a = self.args
        src_url = require_http_url(a.design_tree, "--design-tree 入口")
        if src_url != a.design_tree:
            log(f"  · 已自动清理入口 URL 首尾多余字符：{a.design_tree!r} -> {src_url}")
        q = urlparse(src_url)
        team_id = re.search(r"team_id=(\d+)", q.query)
        team_id = team_id.group(1) if team_id else "0"
        chrome = find_chrome(self.args.chrome)
        if not chrome:
            sys.exit("找不到 Chrome/Edge/Chromium，请用 --chrome 指定可执行文件")
        pw = require_playwright()
        session_dir = (Path(a.session_dir).expanduser() if a.session_dir else
                       Path(tempfile.gettempdir()) /
                       ("save_page_full_" + hashlib.sha1(str(self.out).encode()).hexdigest()[:12]))
        ctx = None
        try:
            src = Path(a.profile).expanduser() if a.profile else find_profile()
            if not src or not src.exists():
                sys.exit("找不到 Chrome 用户数据目录，请用 --profile 指定")
            clone_profile(src, session_dir, heavy=a.full_profile)
            ctx = pw.chromium.launch_persistent_context(
                user_data_dir=str(session_dir), executable_path=chrome, headless=not a.headed,
                args=["--disable-blink-features=AutomationControlled"],
                viewport={"width": a.width, "height": a.height}, ignore_https_errors=True)
            page = ctx.pages[0] if ctx.pages else ctx.new_page()
            headers: dict = {}
            page.on("request", lambda r: headers.update(
                {k: v for k, v in r.headers.items() if k in API_HEADER_KEYS})
                if "/api/nodes" in r.url and "codesign.qq.com" in r.url else None)
            log(f"打开设计树入口 {src_url}")
            page.goto(src_url, wait_until="domcontentloaded", timeout=a.timeout * 1000)
            page.wait_for_timeout(max(a.load_wait, 4000))
            hdr = {k: v for k, v in headers.items() if k in API_HEADER_KEYS}
            if "authorization" not in hdr:
                tok = page.evaluate("() => localStorage.getItem('_dcloud_app_token_')")
                if tok:
                    hdr["authorization"] = "Bearer " + tok.strip('"')
                hdr.setdefault("x-team-id", team_id)
                hdr.setdefault("x-source", "web")
                hdr.setdefault("x-requested-with", "XMLHttpRequest")
            log(f"递归遍历项目树（team_id={team_id}）...")
            res = page.evaluate(DESIGN_TREE_JS,
                                {"base": nodes_api_base(team_id), "headers": hdr})
            self.nodes = res["all"]
            errs = res["errs"]
            if not self.nodes:
                log(f"  ! 未取到任何节点，API 错误：{errs[:5]}")
                return None
            if errs:
                log(f"  ! {len(errs)} 个下钻请求失败：{errs[:5]}")
            return build_links(self.nodes, src_url, team_id)
        except SystemExit:
            raise
        except Exception as e:
            log(f"  ! 遍历失败: {e}")
            traceback.print_exc()
            return None
        finally:
            try:
                if ctx:
                    ctx.close()
            except Exception:
                pass
            try:
                pw.stop()
            except Exception:
                pass
            if not a.keep_session and not a.session_dir:
                shutil.rmtree(session_dir, ignore_errors=True)


# ---------------------------------------------------------------- CLI

def main() -> int:
    ap = argparse.ArgumentParser(
        description="把已登录的完整页面离线归档为本地可浏览的 HTML 站点",
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog="示例：\n"
               "  python3 save_page_full.py --design-tree '<设计树入口URL>' --out ./tree\n"
               "  python3 save_page_full.py --design-tree '<设计树入口URL>' --out ./tree --export-all\n"
               "  python3 save_page_full.py --from-links ./tree/links.json --export 2 --only-type board\n"
               "  python3 save_page_full.py 'https://codesign.qq.com/app/prototype/<ID>/detail' --out ./archive\n"
               "  python3 save_page_full.py <URL> --out ./archive --headed --max-states 80\n")
    ap.add_argument("url", nargs="?", default="", help="要保存的页面地址（design-tree / from-links 模式可省略）")
    ap.add_argument("--design-tree", default="", help="遍历团队设计树，内建生成结构化链接清单 links.json")
    ap.add_argument("--from-links", default="", help="读取已有 links.json 并按其目录结构导出")
    ap.add_argument("--links-only", action="store_true", help="只生成 / 刷新清单，不导出任何页面")
    ap.add_argument("--refresh-links", action="store_true", help="配合 --from-links 使用时先重新爬树刷新清单")
    ap.add_argument("--links-file", default="", help="清单输出路径（默认 <out>/links.json）")
    ap.add_argument("--export", type=int, default=0, help="导出前 N 个叶子（0 = 只生成清单）")
    ap.add_argument("--export-all", action="store_true", help="导出清单中全部叶子")
    ap.add_argument("--only-type", choices=("prototype", "board"), default="", help="只导出指定类型")
    ap.add_argument("--skip-existing", action="store_true", help="跳过已有 index.html 的目录（断点续跑）")
    ap.add_argument("--session-dir", default="", help="共享的临时 profile 副本目录（批量导出时复用）")
    ap.add_argument("--out", default="", help="输出目录（默认 ./saved_pages/<host>_<时间戳>）")
    ap.add_argument("--cdp", default="", help="连接已打开的 Chrome 调试端口，如 http://127.0.0.1:9222")
    ap.add_argument("--profile", default="", help="Chrome 用户数据目录（默认自动探测）")
    ap.add_argument("--chrome", default="", help="Chrome 可执行文件（默认自动探测）")
    ap.add_argument("--version", action="version", version=f"save_page_full.py {__version__}")
    ap.add_argument("--headed", action="store_true", help="显示浏览器窗口")
    ap.add_argument("--width", type=int, default=1600)
    ap.add_argument("--height", type=int, default=1000)
    ap.add_argument("--timeout", type=int, default=60, help="页面加载超时（秒）")
    ap.add_argument("--load-wait", type=int, default=5000, help="首次加载后等待（毫秒）")
    ap.add_argument("--wait", type=int, default=1200, help="每次状态切换后等待（毫秒）")
    ap.add_argument("--max-states", type=int, default=80, help="最多遍历多少个菜单/tab/目录节点")
    ap.add_argument("--selector", action="append", default=[], help="追加自定义可点击元素选择器，可重复")
    ap.add_argument("--no-crawl", action="store_true", help="不遍历菜单/tab/目录节点")
    ap.add_argument("--no-shots", action="store_true", help="不生成全页截图")
    ap.add_argument("--no-fetch", action="store_true", help="不做资源补抓")
    ap.add_argument("--no-mhtml", action="store_true", help="不生成 MHTML 单文件备份")
    ap.add_argument("--no-standalone", action="store_true", help="不生成自包含单文件查看器 standalone.html")
    ap.add_argument("--no-original", action="store_true", help="不生成原始页面重建版")
    ap.add_argument("--fetch-rounds", type=int, default=2, help="补抓轮数")
    ap.add_argument("--max-fetch", type=int, default=1500, help="每轮补抓上限")
    ap.add_argument("--workers", type=int, default=16, help="补抓并发数")
    ap.add_argument("--max-asset-mb", type=int, default=25, help="单个资源大小上限（MB）")
    ap.add_argument("--keep-js", action="store_true", help="静态快照中保留 script 标签")
    ap.add_argument("--keep-session", action="store_true", help="保留临时 profile 副本")
    ap.add_argument("--full-profile", action="store_true",
                    help="连同 IndexedDB / 缓存一起复制（慢，仅在登录态存于 IndexedDB 时需要）")
    a = ap.parse_args()
    # 容错：复制命令时混入的中文引号 / 零宽字符，在这里统一剥掉
    raw_url, raw_tree = a.url, a.design_tree
    a.url = clean_url(a.url)
    a.design_tree = clean_url(a.design_tree)
    a.cdp = clean_url(a.cdp)
    if a.url != raw_url or a.design_tree != raw_tree:
        log("  · 已自动清理参数首尾多余字符（中文引号 / 零宽字符）")

    if a.design_tree or a.from_links:
        if a.design_tree:
            a.design_tree = require_http_url(a.design_tree, "--design-tree 入口")
        if a.out:
            out = Path(a.out).expanduser().resolve()
        else:
            tag = re.search(r"team_id=(\d+)", a.design_tree or "")
            out = (Path.cwd() / "saved_pages" /
                   f"design_tree_{tag.group(1) if tag else 'links'}_{datetime.now():%Y%m%d_%H%M%S}").resolve()
        out.mkdir(parents=True, exist_ok=True)
        log(f"输出目录：{out}")
        return DesignTreeRunner(a, out).run()

    if not a.url:
        sys.exit("请提供完整的 http(s) 地址，或用 --design-tree / --from-links")
    a.url = require_http_url(a.url, "页面地址")
    if a.out:
        out = Path(a.out).expanduser().resolve()
    else:
        host = urlparse(a.url).netloc.replace(":", "_")
        out = (Path.cwd() / "saved_pages" / f"{host}_{datetime.now():%Y%m%d_%H%M%S}").resolve()
    out.mkdir(parents=True, exist_ok=True)
    log(f"输出目录：{out}")
    if is_board_url(a.url):
        return BoardExporter(a, out).run()
    return Archiver(a, out).run()


if __name__ == "__main__":
    sys.exit(main())
