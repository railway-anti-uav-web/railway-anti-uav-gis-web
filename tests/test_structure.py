"""检查包入口、中文说明和独立文档。算法应放在有明确名称的实现文件里。"""

import ast
from pathlib import Path
import unittest

ROOT = Path(__file__).resolve().parents[1]


class PackageStructure(unittest.TestCase):
    """用语法树区分导出语句和实际计算，防止模型实现再次写入初始化文件。"""

    def test_init_exports(self):
        """包入口只能有说明、导入和静态的 __all__ 名单。"""
        for root in (ROOT / "model_library", ROOT / "backend" / "api", ROOT / "backend" / "engine",
                     ROOT / "backend" / "verification", ROOT / "backend" / "services",
                     ROOT / "backend" / "database", ROOT / "backend" / "toksim_bridge"):
            for file in root.rglob("__init__.py"):
                tree = ast.parse(file.read_text(encoding="utf8"))
                self.assertTrue(ast.get_docstring(tree), str(file))
                for node in tree.body[1:]:
                    if isinstance(node, (ast.Import, ast.ImportFrom)):
                        continue
                    self.assertIsInstance(node, ast.Assign, str(file))
                    self.assertEqual([target.id for target in node.targets], ["__all__"])
                    self.assertTrue(all(isinstance(s, str) for s in ast.literal_eval(node.value)))

    def test_documentation(self):
        """每个实现包必须有 README，每个模块、类和函数都必须带中文用途说明。"""
        for root in (ROOT / "model_library", ROOT / "backend" / "api", ROOT / "backend" / "engine",
                     ROOT / "backend" / "verification", ROOT / "backend" / "services",
                     ROOT / "backend" / "database", ROOT / "backend" / "toksim_bridge"):
            for file in root.rglob("*.py"):
                self.assertTrue((file.parent / "README.md").is_file(), str(file))
                tree = ast.parse(file.read_text(encoding="utf8"))
                for node in ast.walk(tree):
                    if isinstance(node, (ast.Module, ast.ClassDef, ast.FunctionDef, ast.AsyncFunctionDef)):
                        self.assertRegex(ast.get_docstring(node) or "", "[一-龥]",
                                         f"{file} {getattr(node, 'name', '')}")
