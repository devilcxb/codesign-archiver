#!/usr/bin/env bash
# 常用命令速查（把 <TEAM_ID> / <ID> 换成实际值）
set -euo pipefail
cd "$(dirname "$0")/.."

ENTRY='https://codesign.qq.com/app/design?team_id=<TEAM_ID>'
TREE='./saved_pages/tree'

# 1) 只生成 links.json（内建爬树，同时产出 tree.json 与 README.md）
python3 save_page_full.py --design-tree "$ENTRY" --out "$TREE" --links-only

# 2) 小规模验证：只导出前 2 个设计稿
# python3 save_page_full.py --from-links "$TREE/links.json" --export 2 --only-type board

# 3) 全量导出（目录结构与线上一致，可断点续跑）
# python3 save_page_full.py --from-links "$TREE/links.json" --export-all --skip-existing

# 4) 单个页面
# python3 save_page_full.py 'https://codesign.qq.com/app/prototype/<ID>/detail' --out ./saved_pages/one
