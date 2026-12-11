# Changelog

## 1.0.1

- 修复从文档 / 聊天窗口复制命令时混入中文全角引号（`‘` / `’` / `“` / `”`）导致的
  `Cannot navigate to invalid URL`。
- 新增 `clean_url()` / `require_http_url()`：自动剥除首尾引号与零宽字符，
  非法地址给出明确中文提示而不是一整段 Playwright 调用栈。
- 覆盖 `--design-tree`、位置参数 `url`、`--cdp` 与清单内的 URL；离线单测增至 14 项。

## 1.0.0

首个可提交到 GitHub 的工程版本。

- 将 `links.json` 的生成流程完整内建到 `save_page_full.py`：
  设计树递归遍历、节点分类、清单构造、说明文档与原始节点快照全部由脚本自身完成，
  不再需要任何外部探针 / 临时脚本。
- 新增 `--links-only`、`--refresh-links`、`--links-file`、`--skip-existing`、
  `--chrome`、`--version`。
- 生成阶段额外落地 `tree.json`（原始节点）与自动生成的 `README.md`。
- `playwright` 改为导入时可选、启动浏览器时才校验，支持纯函数离线自测。
- 补齐工程文件：`README.md`、`requirements.txt`、`.gitignore`、`LICENSE`、
  `docs/`、`examples/`、`tests/`、GitHub Actions CI。
- 支持原型 `detail` 与设计稿 `board` 两类叶子的导出，目录结构与线上 `display_path` 一致。
