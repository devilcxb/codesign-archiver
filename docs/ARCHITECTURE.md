# 实现原理

## 1. 登录态

`clone_profile()` 只复制 Chrome 用户数据目录里的小块文件（Cookies、Preferences、
Local Storage、Session Storage 等）到系统临时目录，`launch_persistent_context()`
用这份副本启动浏览器。好处：

- 不需要重新登录，也不需要用户导出 cookie；
- 不改动、不锁定正在运行的 Chrome 原 profile；
- 默认不复制 IndexedDB / Cache（体积大），需要时用 `--full-profile`。

`--cdp` 走另一条路：连接已打开 `--remote-debugging-port` 的 Chrome，直接复用会话。

## 2. 资源录制与改写

`page.on("response")` 全量录制响应，按「URL → 本地文件名」建立 `url_map`，
内容哈希去重，落到 `assets/`。之后对 DOM 快照与文本文件做 URL 改写：

- `src` / `href` / `srcset` / 内联 `style` / CSS `url()` / `<base>` 全部替换为相对路径；
- 从录制的 JSON / JS / CSS 里再提取 URL 与相对路径做多轮并发补抓（`--fetch-rounds`、`--workers`）；
- Axure 原型的 `data.json` 图片清单用于建立 `images/...` → 本地文件的映射；
- iconfont 等 CSS 相对 `url()` 用 basename → assets 映射修补；
- 移除 `<base href="/app/">`，避免 `file://` 下解析成 `file:///app/`。

## 3. 多状态快照

`collect_candidates()` 用 `NAV_CANDIDATE_SELECTORS` 找出可点击的菜单 / tab / 树节点，
过滤危险词（删除、退出、登出等），逐个点击后等待 iframe 切换与图片就绪，再保存
渲染后 DOM 快照和全页截图。快照按内容哈希去重。

为了让「点快照里原本的 tab」也能切换，注入 `NAV_SWITCH_JS`：

- 每个候选元素打上稳定标识 `data-arch-key`（文本 hash + 出现序号），避免按 DOM 顺序编号漂移；
- `KEYMAP` 记录 key → 状态文件；
- 快照内点击时通过 `postMessage({__arch_switch, __arch_text})` 通知外层查看器切换；
- `000 初始页面` 也参与打标，保证默认页点 tab 有反应。

`index.html` 查看器左侧是状态列表，右侧可切换「渲染快照 / 全页截图」；
`standalone.html` 把截图内嵌为 data URI，是「单文件但可切换」的版本。

关于 MHTML：`Page.captureSnapshot` 生成的 `page.mhtml` 只是 Chrome 静态单页备份，
格式本身不执行脚本、且只含一个状态，所以里面点 tab 不会切换。它仅作为备份保留。

## 4. 设计树 → links.json（内建流程）

入口是团队设计页 `https://codesign.qq.com/app/design?team_id=<TEAM_ID>`。

```
DesignTreeRunner.run()
  └─ generate_links()
       ├─ crawl()
       │    ├─ 打开入口，page.on("request") 捕获 /api/nodes 的认证头
       │    │   （authorization: Bearer …、x-team-id、x-source、x-requested-with）
       │    ├─ 未捕获到时从 localStorage._dcloud_app_token_ 兜底
       │    └─ page.evaluate(DESIGN_TREE_JS) 在页面上下文里递归 fetch
       │         /api/nodes?...&parent_id=<id>  （BFS，seen 去重，收集错误）
       ├─ build_links(nodes)  → 分类 + display_path → dir/url
       └─ 写 links.json / tree.json / README.md
```

**为什么用页面内 `fetch` 而不是 Playwright 的 `APIRequestContext`**：
裸 API 上下文缺少站点注入的认证头，会 401；页面上下文自带 cookie 与请求头。

节点分类见 `node_kind()`：文件夹（`type=designs & mode=node`）继续下钻，
原型（`model=prototype`）与 设计稿（`model=design`）成为叶子。
`display_path` 是 `[{'id','name'}, …]`，`path_names()` 转成经 `safe_name()` 处理的目录名数组。

`tree.json` 保存全部原始节点，在不重新登录的情况下可以离线重建 / 重新分类清单。

## 5. 批量导出

`run()` 读清单（或本轮刚生成的清单），按 `dir` 拼出目标目录，逐个调用
`Archiver`（原型）或 `BoardExporter`（设计稿）；两者共用 `--session-dir` 里的登录态副本，
最后统一清理。`--skip-existing` 用于断点续跑。

## 6. 设计稿（board）为什么单独处理

board 页面用 canvas 渲染，DOM 里没有 `<img>`，常规快照拿不到原图。
`BoardExporter` 改为请求：

```
/api/designs/<id>/screens?...&per_page=100&total=1000&page=1
```

拿到画板清单后用 `cdn_host + original_path` 下载原图（CDN 需要 Referer 头），
落地 `assets/screens/`，同时保存标注 / 切片 JSON 到 `assets/meta/`，
最后用 `BOARD_VIEWER_TPL` 生成可切换画板、可缩放的 `index.html`。

## 7. 已知边界

- 站点改版时需要同步更新选择器、API 路径与分类规则；
- 只覆盖「点得到」和「能从资源里推断出」的内容；
- 归档产物可能很大（大型原型数百 MB），批量导出建议配合 `--no-shots` / `--no-mhtml` 等参数。
