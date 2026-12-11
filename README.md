# codesign-archiver

把 **CoDesign（codesign.qq.com）上已登录的完整页面**离线归档为本地可浏览的 HTML 站点：复用本机 Chrome 登录态，录制全部网络响应，逐个点击菜单 / tab / 目录节点保存每个状态，并把所有 URL 改写为相对路径。

此外内建**团队设计树遍历**：递归下钻所有项目文件夹，直到叶子 `detail`（原型）或 `board`（设计稿），生成结构化清单 `links.json`，并能按线上目录层级批量导出。`links.json` 的生成过程完全在 `save_page_full.py` 内完成，不依赖任何外部探针脚本。

> ⚠️ 本工具用于**归档你自己有权访问的内容**。归档产物包含线上项目结构与素材，请勿把 `saved_pages/`、`links.json`、`tree.json` 或登录态副本提交到公开仓库；`.gitignore` 已默认排除。

---

## 功能一览

| 能力 | 说明 |
| --- | --- |
| 登录态复用 | 自动复制 Chrome profile 里的 cookie / localStorage 到临时目录，或连接已有 CDP 端口；不改动原 profile、不干扰正在运行的浏览器 |
| 全量资源录制 | 录制会话中每一个响应（HTML/CSS/JS/图片/字体/XHR/fetch/JSON）落地 `assets/` |
| 多状态快照 | 自动点击菜单 / tab / 树节点，逐个保存渲染后 DOM 快照 + 全页截图，按内容哈希去重 |
| 离线可点 | `index.html` 左侧列表、以及快照内原本的左侧目录 / tab 都能切换状态；`standalone.html` 为单文件可切换版 |
| blob: iframe | 单独落地 iframe 内部 DOM，替换本地无法复现的 blob URL |
| 资源补抓 | 从 JSON / JS / CSS 里再提取资源地址并发补抓，补齐未主动加载的图片与原型页 |
| 设计树遍历 | `/api/nodes?parent_id=...` 递归下钻 → `links.json` + `tree.json` + `README.md` |
| 设计稿导出 | 画布是 canvas 时改从 `/api/designs/<id>/screens` 取画板清单，下载原图并生成查看器 |
| 目录保真 | 按节点 `display_path` 层级落盘，本地结构与线上项目树一致 |

## 环境要求

- Python 3.10+（脚本使用了 `str | None` 等类型标注语法）
- 本机已安装 Chrome / Edge / Chromium（**不需要** `playwright install` 下载 Chromium）
- 已在 Chrome 中登录 CoDesign
- 依赖：`pip install -r requirements.txt`

```bash
git clone <your-repo-url>
cd codesign-archiver
python3 -m venv .venv && source .venv/bin/activate
pip install -r requirements.txt
python3 save_page_full.py --version
```

> 从文档 / 聊天窗口复制命令时留意引号：中文全角引号 `‘` `’` 会被 shell 当成 URL 的一部分。
> 脚本会自动清理首尾引号与零宽字符（1.0.1 起）；手动改的话请统一用英文半角引号，
> zsh 下 URL 含 `?`，不加引号会被当成通配符而报 `no matches found`。

## 三种模式

### 1. 单页面导出

脚本自动识别原型 `detail` 与设计稿 `board`：

```bash
python3 save_page_full.py 'https://codesign.qq.com/app/prototype/<ID>/detail' --out ./archive/proto
python3 save_page_full.py 'https://codesign.qq.com/app/design/<ID>/board'     --out ./archive/board
```

常用参数：`--headed`（显示浏览器）、`--max-states 200`（大型原型需调大）、
`--fetch-rounds 3`、`--selector '.t-tree__label'`（追加可点击元素选择器）、
`--cdp http://127.0.0.1:9222`（连接已打开的 Chrome 调试端口）。

### 2. 设计树：生成 links.json（核心整合流程）

```bash
python3 save_page_full.py --design-tree 'https://codesign.qq.com/app/design?team_id=<TEAM_ID>' \
                          --out ./saved_pages/tree
```

一条命令内完成：打开设计树入口 → 捕获 API 认证头 → 用页面内 `fetch` 递归请求
`/api/nodes?parent_id=...` → 节点分类 → 写出产物。无需任何外部脚本：

```
saved_pages/tree/
├── links.json      结构化叶子清单（--from-links 的输入）
├── tree.json       本次爬取的全部原始节点（含 display_path，可离线重建清单）
└── README.md       由脚本自动生成的说明文档
```

`links.json` 结构：

```json
{
  "source": "https://codesign.qq.com/app/design?team_id=<TEAM_ID>",
  "team_id": "<TEAM_ID>",
  "created": "2026-12-11 13:54:14",
  "stats": {"nodes": 240, "folders": 57, "prototypes": 80, "boards": 103, "others": 0, "max_level": 3},
  "links": [
    {
      "id": "617339583297695",
      "name": "财务预算看板demo",
      "type": "board",
      "url": "https://codesign.qq.com/app/design/617339583297695/board",
      "dir": "媒资域系统/财务预算看板demo",
      "path": ["媒资域系统", "财务预算看板demo"],
      "level": 2, "updated_at": "...", "pages_count": null
    }
  ]
}
```

`type` 为 `prototype` 或 `board`；`dir` 即本地相对目录，与线上 `display_path` 一致。

节点分类规则（`/api/nodes` 返回字段）：

| 类型 | 判定 |
| --- | --- |
| 文件夹 | `type=designs` 且 `mode=node`（继续下钻） |
| 原型 | `model=prototype` / `morph_type=prototypes` / `type in (axure, prototypes)` |
| 设计稿 | `model=design` / `morph_type=designs` |

### 3. 按清单批量导出（目录与线上一致）

```bash
# 一次命令：爬树 + 生成清单 + 全量导出
python3 save_page_full.py --design-tree '<入口URL>' --out ./saved_pages/tree --export-all

# 只导出前 2 个 board 做小规模验证
python3 save_page_full.py --design-tree '<入口URL>' --export 2 --only-type board

# 按已有清单导出
python3 save_page_full.py --from-links ./saved_pages/tree/links.json --export-all

# 先刷新清单再导出 / 断点续跑 / 只导出原型
python3 save_page_full.py --from-links ./saved_pages/tree/links.json --refresh-links --export 2
python3 save_page_full.py --from-links ./saved_pages/tree/links.json --export-all --skip-existing
python3 save_page_full.py --from-links ./saved_pages/tree/links.json --export-all --only-type prototype
```

输出目录形如：

```
saved_pages/tree/
├── links.json  tree.json  README.md
└── 媒资域系统/
    └── 财务预算看板demo/
        ├── index.html        设计稿查看器（左侧切换画板、右侧缩放）
        ├── manifest.json
        └── assets/screens/…  各画板原图
    └── 库存管理/
        ├── index.html        原型查看器（左侧/tab 可切换状态）
        ├── standalone.html
        ├── states/ shots/ assets/ manifest.json README.txt
```

同名原型与设计稿在同一文件夹下会加 `_prototype` / `_board` 后缀，避免互相覆盖。

## 主要参数

| 参数 | 默认值 | 说明 |
| --- | --- | --- |
| `--design-tree` | — | 设计树入口 URL，内建生成 `links.json` |
| `--from-links` | — | 读取已有清单并按其目录结构导出 |
| `--links-only` | off | 只生成 / 刷新清单，不导出 |
| `--refresh-links` | off | 与 `--from-links` 合用时先重新爬树 |
| `--links-file` | `<out>/links.json` | 自定义清单输出路径 |
| `--export N` / `--export-all` | 0 | 导出前 N 个 / 全部叶子 |
| `--only-type` | 全部 | `prototype` 或 `board` |
| `--skip-existing` | off | 跳过已有 `index.html` 的目录（断点续跑） |
| `--out` | `./saved_pages/<host>_<时间戳>` | 输出目录 |
| `--profile` / `--chrome` | 自动探测 | Chrome 用户数据目录 / 可执行文件 |
| `--cdp` | — | 连接已打开的 Chrome 调试端口 |
| `--session-dir` | 临时目录 | 批量导出时复用同一份登录态副本 |
| `--max-states` | 80 | 最多遍历多少个菜单 / tab / 目录节点 |
| `--fetch-rounds` / `--workers` | 2 / 16 | 补抓轮数 / 并发数 |
| `--no-shots` / `--no-mhtml` / `--no-standalone` / `--no-original` | — | 关闭耗时产物，加快批量导出 |
| `--full-profile` | off | 连同 IndexedDB / 缓存一起复制（慢，登录态在 IndexedDB 时才需要） |

完整列表见 `python3 save_page_full.py --help`。

## 打开产物

双击任意叶子目录下的 **`index.html`** 即可，全部为相对路径，`file://` 下可直接浏览，无需联网或启动服务器。

- `standalone.html`：内嵌全部截图的单文件查看器，也可切换状态。
- `page.mhtml`：只是 Chrome 的静态单页备份，**MHTML 不执行脚本且只含一个状态**，点里面的 tab 不会切换，请勿当作可交互版本使用。

## 工作原理

详见 [docs/ARCHITECTURE.md](docs/ARCHITECTURE.md)，常见问题见 [docs/FAQ.md](docs/FAQ.md)。

简要数据流：

```
Chrome profile 副本 ──> Playwright 上下文 ──> 页面 + 全量 response 录制 ──> assets/
                                        ├─> DOM 快照（点击每个 tab 后）──> states/ shots/
                                        ├─> 资源 URL 改写 / 补抓 ────────> index.html
设计树入口 ──> /api/nodes 递归 ──> build_links() ──> links.json / tree.json / README.md
                                        └──> 按 display_path 批量导出 ──> <项目目录>/index.html
```

## 验证过的规模

在真实团队设计树上的实测结果（供参数调优参考）：

- 设计树：240 个节点 = 57 文件夹 + 80 原型 + 103 设计稿 → 183 条唯一叶子链接，最大层级 3。
- 某大型原型：157 个状态、4874 个资源、资源体 87.2 MB，15075 处本地引用 0 缺失、0 失败请求、0 JS 错误。
- 某设计稿：10 个画板原图，查看器切换与缩放正常。

工程自带离线自测（不需要登录、不需要浏览器）：

```bash
python3 -m unittest discover -s tests -v
```

## 推送到 GitHub

工程已初始化为 git 仓库并完成了首次提交，只需添加远端：

```bash
cd codesign-archiver
git remote add origin git@github.com:<you>/codesign-archiver.git
git branch -M main
git push -u origin main
```

`.gitignore` 已排除 `saved_pages/`、`links.json`、`tree.json`、`*.mhtml`、`__pycache__/`、
`.DS_Store`、虚拟环境与登录态副本；提交前可用 `git status --short` 确认没有产物混入。

## 局限

- 只保存「能被点击到的状态」与「被录制 / 能从资源里推断出的 URL」；需要服务端实时计算且未被触发的内容不会凭空出现。
- 依赖站点当前 DOM / API 结构；CoDesign 改版后可能需调整 `NAV_CANDIDATE_SELECTORS`、`DESIGN_TREE_JS`、`node_kind()`。
- 登录态来自本机 Chrome，属于敏感数据：临时副本在系统临时目录，默认用完即删。

## License

[MIT](LICENSE)
