# -*- coding: utf-8 -*-
"""纯离线自测：不启动浏览器、不需要登录态、不访问网络。

覆盖 links.json 生成流程的核心逻辑：节点分类、路径构造、清单结构、
产物落地（links.json / tree.json / README.md）与 --links-only 流程。
运行： python3 -m unittest discover -s tests -v
"""
import argparse
import importlib.util
import json
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location("save_page_full", ROOT / "save_page_full.py")
m = importlib.util.module_from_spec(spec)
sys.modules["save_page_full"] = m
spec.loader.exec_module(m)

SOURCE = "https://codesign.qq.com/app/design?team_id=000000"

NODES = [
    {"id": "1", "name": "示例项目", "type": "designs", "mode": "node", "_level": 0,
     "display_path": [{"id": "1", "name": "示例项目"}]},
    {"id": "2", "name": "示例原型A", "model": "prototype", "_level": 1,
     "display_path": [{"id": "1", "name": "示例项目"}, {"id": "2", "name": "示例原型A"}]},
    {"id": "3", "name": "示例设计稿B", "model": "design", "morph_type": "designs", "_level": 1,
     "display_path": [{"id": "1", "name": "示例项目"}, {"id": "3", "name": "示例设计稿B"}]},
    {"id": "4", "name": "示例原型C", "type": "axure", "_level": 2,
     "display_path": [{"id": "1", "name": "示例项目"},
                      {"id": "9", "name": "子目录"}, {"id": "4", "name": "示例原型C"}]},
    {"id": "5", "name": "未知类型", "_level": 2, "display_path": []},
]


def make_args(**kw):
    d = dict(
        url="", design_tree=SOURCE, from_links="", links_only=False, refresh_links=False,
        links_file="", export=0, export_all=False, only_type="", skip_existing=False,
        session_dir="", out="", cdp="", profile="", chrome="", headed=False,
        width=1600, height=1000, timeout=60, load_wait=5000, wait=1200,
        max_states=80, selector=[], no_crawl=False, no_shots=False, no_fetch=False,
        no_mhtml=False, no_standalone=False, no_original=False, fetch_rounds=2,
        max_fetch=1500, workers=16, max_asset_mb=25, keep_js=False,
        keep_session=False, full_profile=False,
    )
    d.update(kw)
    return argparse.Namespace(**d)


class TestHelpers(unittest.TestCase):
    def test_import_does_not_require_playwright(self):
        # 模块导入本身不应因缺少 playwright 而退出
        self.assertTrue(hasattr(m, "build_links"))
        self.assertTrue(callable(m.require_playwright))

    def test_node_kind(self):
        self.assertEqual(m.node_kind(NODES[0]), "folder")
        self.assertEqual(m.node_kind(NODES[1]), "prototype")
        self.assertEqual(m.node_kind(NODES[2]), "board")
        self.assertEqual(m.node_kind(NODES[3]), "prototype")
        self.assertEqual(m.node_kind(NODES[4]), "other")
        self.assertEqual(m.node_kind({"model": "design"}), "board")
        self.assertEqual(m.node_kind({"morph_type": "prototypes"}), "prototype")

    def test_path_names(self):
        self.assertEqual(m.path_names(NODES[3]), ["示例项目", "子目录", "示例原型C"])
        self.assertEqual(m.path_names({"name": "无路径"}), ["无路径"])
        self.assertEqual(m.path_names({"name": "非法/名:字"}), ["非法_名_字"])

    def test_url_builders(self):
        self.assertEqual(m.prototype_url("42"),
                         "https://codesign.qq.com/app/prototype/42/detail")
        self.assertEqual(m.board_url("42"),
                         "https://codesign.qq.com/app/design/42/board")
        self.assertTrue(m.is_board_url("https://codesign.qq.com/app/design/42/board"))
        self.assertTrue(m.is_board_url("https://codesign.qq.com/app/design/42/board?x=1"))
        self.assertFalse(m.is_board_url("https://codesign.qq.com/app/prototype/42/detail"))
        self.assertIn("parent_id=7", m.nodes_api_base("000000", 7))
        self.assertNotIn("parent_id", m.nodes_api_base("000000"))

    def test_safe_name(self):
        self.assertEqual(m.safe_name("【设计稿】2.1.3"), "_设计稿_2.1.3")
        self.assertEqual(m.safe_name(" a b "), "a_b")
        self.assertEqual(m.safe_name(""), "state")

    def test_clean_url_strips_wrappers(self):
        good = "https://codesign.qq.com/app/design?team_id=000000"
        # 复现真实故障：开头英文单引号 + 结尾中文全角引号 ‘
        self.assertEqual(m.clean_url("'" + good + "‘"), good)
        self.assertEqual(m.clean_url("‘" + good + "‘"), good)
        self.assertEqual(m.clean_url("“" + good + "”"), good)
        self.assertEqual(m.clean_url('"' + good + '"'), good)
        self.assertEqual(m.clean_url("\u200b" + good + "\u200b"), good)
        self.assertEqual(m.clean_url("  " + good + "  "), good)
        self.assertEqual(m.clean_url(good), good)
        self.assertEqual(m.require_http_url("'" + good + "‘"), good)

    def test_require_http_url_rejects_invalid(self):
        with self.assertRaises(SystemExit) as cm:
            m.require_http_url("codesign.qq.com/app/design", "--design-tree 入口")
        self.assertIn("中文引号", str(cm.exception))


class TestBuildLinks(unittest.TestCase):
    def setUp(self):
        self.doc = m.build_links(NODES, SOURCE, "000000")

    def test_stats(self):
        st = self.doc["stats"]
        self.assertEqual(st["nodes"], 5)
        self.assertEqual(st["folders"], 1)
        self.assertEqual(st["prototypes"], 2)
        self.assertEqual(st["boards"], 1)
        self.assertEqual(st["others"], 1)
        self.assertEqual(st["max_level"], 2)

    def test_links(self):
        links = self.doc["links"]
        self.assertEqual(len(links), 3)
        by_name = {x["name"]: x for x in links}
        a = by_name["示例原型A"]
        self.assertEqual(a["type"], "prototype")
        self.assertEqual(a["url"], m.prototype_url("2"))
        self.assertEqual(a["dir"], "示例项目/示例原型A")
        self.assertEqual(a["path"], ["示例项目", "示例原型A"])
        b = by_name["示例设计稿B"]
        self.assertEqual(b["type"], "board")
        self.assertEqual(b["url"], m.board_url("3"))
        self.assertEqual(by_name["示例原型C"]["dir"], "示例项目/子目录/示例原型C")
        self.assertEqual(set(a) & {"id", "name", "type", "url", "dir", "path", "level"},
                         {"id", "name", "type", "url", "dir", "path", "level"})
        self.assertEqual(self.doc["team_id"], "000000")
        self.assertEqual(self.doc["source"], SOURCE)

    def test_unique_urls(self):
        urls = [x["url"] for x in self.doc["links"]]
        self.assertEqual(len(urls), len(set(urls)))


class TestGenerateLinks(unittest.TestCase):
    """验证 links.json 生成流程的完整落地能力（不启动浏览器）。"""

    def _runner_with_fake_crawl(self, args, out):
        r = m.DesignTreeRunner(args, out)

        def fake_crawl():
            r.nodes = NODES
            return m.build_links(NODES, args.design_tree, "000000")

        r.crawl = fake_crawl
        return r

    def test_generate_links_writes_all_artifacts(self):
        with tempfile.TemporaryDirectory() as td:
            out = Path(td) / "tree"
            r = self._runner_with_fake_crawl(make_args(), out)
            doc = r.generate_links()
            self.assertIsNotNone(doc)
            doc2 = json.loads((out / "links.json").read_text(encoding="utf-8"))
            self.assertEqual(len(doc2["links"]), 3)
            tree = json.loads((out / "tree.json").read_text(encoding="utf-8"))
            self.assertEqual(len(tree["nodes"]), 5)
            readme = (out / "README.md").read_text(encoding="utf-8")
            for kw in ("links.json", "tree.json", "--export-all", "--from-links", SOURCE):
                self.assertIn(kw, readme)

    def test_custom_links_file(self):
        with tempfile.TemporaryDirectory() as td:
            out = Path(td) / "tree"
            lf = Path(td) / "custom" / "mylinks.json"
            args = make_args(links_file=str(lf))
            r = self._runner_with_fake_crawl(args, out)
            r.generate_links()
            self.assertEqual(r.links_path(), lf.resolve())
            self.assertTrue(lf.is_file())
            self.assertFalse((out / "links.json").exists())

    def test_links_only_does_not_export(self):
        with tempfile.TemporaryDirectory() as td:
            out = Path(td) / "tree"
            args = make_args(links_only=True, export_all=True)
            r = self._runner_with_fake_crawl(args, out)
            self.assertEqual(r.run(), 0)
            self.assertTrue((out / "links.json").exists())
            # 未触发任何导出，不应产生叶子目录
            self.assertFalse((out / "示例项目").exists())

    def test_load_sample_links(self):
        args = make_args(design_tree="", from_links=str(ROOT / "examples" / "links.sample.json"))
        with tempfile.TemporaryDirectory() as td:
            r = m.DesignTreeRunner(args, Path(td) / "tree")
            doc = r.load_links()
            self.assertEqual(len(doc["links"]), 4)
            self.assertEqual({x["type"] for x in doc["links"]}, {"prototype", "board"})


if __name__ == "__main__":
    unittest.main(verbosity=2)
