# 常见问题

**Q：报 `Cannot navigate to invalid URL`，URL 前后带着引号？**
从文档 / 聊天窗口复制命令时，英文引号常被转成中文全角引号（`‘` `’` `“` `”`），
shell 会把它当成 URL 的一部分。脚本 1.0.1 起会自动剥除首尾引号与零宽字符，
正常情况直接重跑即可；也可手动把首尾统一成英文半角单引号。
注意 zsh 下 URL 里的 `?` 会被当作通配符，**不能省略引号**：

```bash
python3 save_page_full.py --design-tree 'https://codesign.qq.com/app/design?team_id=151122' --out ./saved_pages/tree
```

**Q：为什么点 `page.mhtml` 里的 tab 没反应？**
MHTML 格式不执行脚本，而且只保存了单个状态。请用 `index.html`（可切换、相对路径）
或 `standalone.html`（单文件、内嵌截图、也可切换）。

**Q：需要 `playwright install` 下载浏览器吗？**
不需要。脚本调用系统已安装的 Chrome / Edge / Chromium，可用 `--chrome` 显式指定路径。

**Q：报「找不到 Chrome 用户数据目录」或抓到的是未登录页面？**
用 `--profile` 指定实际的用户数据目录（macOS 通常是
`~/Library/Application Support/Google/Chrome`）。若登录态存在 IndexedDB，再加
`--full-profile`。也可以用 `--cdp http://127.0.0.1:9222` 连接已打开的 Chrome。

**Q：设计树遍历返回 0 个节点 / API 401？**
说明认证头没抓到。确认已在 Chrome 登录、入口 URL 的 `team_id` 正确，
可加 `--headed` 观察页面；必要时提高 `--load-wait` 让页面先发出 `/api/nodes` 请求。

**Q：原型只导出了一部分页面？**
`--max-states` 默认 80，大型原型需调大（实测 157 个状态用 200），并配合
`--fetch-rounds 3`。查看日志里的状态数与失败请求数。

**Q：图片显示为破图？**
通常是补抓轮数不足或 Axure `images/...` 相对路径没建立映射。提高 `--fetch-rounds`、
确认 `--no-fetch` 未启用；检查 `manifest.json` 的 url → 本地文件映射。

**Q：`links.json` / `tree.json` 能提交到 GitHub 吗？**
不建议：包含内部项目名、ID 与素材地址，且 `links.json` 是运行产物。
`.gitignore` 已排除，仓库里只保留 `examples/links.sample.json` 脱敏样例。

**Q：全量导出中断了怎么办？**
加 `--skip-existing` 重跑，已有 `index.html` 的目录会被跳过；
配合 `--session-dir` 复用登录态副本可以更快。

**Q：线上同一文件夹下有同名的原型和设计稿会冲突吗？**
不会，第二个会加 `_prototype` / `_board` 后缀。

**Q：支持 Windows / Linux 吗？**
脚本内置 macOS / Linux / Windows 的 Chrome 与 profile 候选路径，
也可用 `--chrome` / `--profile` 显式指定；但自动化只在 macOS + 系统 Chrome 上实测过。
