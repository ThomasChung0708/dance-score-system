from __future__ import annotations

import compileall
from pathlib import Path
import re
import unittest


ROOT = Path(__file__).resolve().parents[1]
TOOLS_DIR = ROOT / 'tools'
TOOL_PATH_PATTERN = re.compile(
    r'(?<![A-Za-z0-9_.-])tools[/\\][A-Za-z0-9_./\\-]+\.py\b'
)
TOOL_MODULE_PATTERN = re.compile(
    r'(?:^|\s)-m\s+(tools(?:\.[A-Za-z0-9_]+)+)\b'
)


def extract_cmd_tool_targets(cmd_path: Path) -> list[Path]:
    text = cmd_path.read_text(encoding='utf-8')
    targets: list[Path] = []
    for match in TOOL_PATH_PATTERN.finditer(text):
        relative = match.group(0).replace('\\', '/')
        targets.append(ROOT / relative)
    for match in TOOL_MODULE_PATTERN.finditer(text):
        parts = match.group(1).split('.')
        module_file = ROOT.joinpath(*parts).with_suffix('.py')
        package_init = ROOT.joinpath(*parts, '__init__.py')
        targets.append(package_init if package_init.is_file() else module_file)
    return targets


class ToolsLayoutTests(unittest.TestCase):
    def test_cmd_launchers_reference_existing_tool_targets(self):
        discovered: list[tuple[str, Path]] = []
        for cmd_path in sorted(ROOT.glob('*.cmd')):
            for target in extract_cmd_tool_targets(cmd_path):
                discovered.append((cmd_path.name, target))
        self.assertIn(
            ('OCRRegression.cmd', TOOLS_DIR / 'ocr_regression.py'),
            discovered,
        )
        missing = [
            f'{cmd_name} -> {target.relative_to(ROOT).as_posix()}'
            for cmd_name, target in discovered
            if not target.is_file()
        ]
        self.assertEqual(missing, [])

    def test_tools_directory_compiles_without_errors(self):
        self.assertTrue(compileall.compile_dir(TOOLS_DIR, quiet=1))

    def test_tools_readme_lists_every_active_root_script(self):
        readme_path = TOOLS_DIR / 'README.md'
        self.assertTrue(readme_path.is_file())
        readme_text = readme_path.read_text(encoding='utf-8')
        active_scripts = sorted(p.name for p in TOOLS_DIR.glob('*.py'))
        self.assertGreater(len(active_scripts), 0)
        missing_active = [
            f'tools/{name}'
            for name in active_scripts
            if f'tools/{name}' not in readme_text
        ]
        self.assertEqual(missing_active, [])
        archive_dir = TOOLS_DIR / 'archive'
        archived_scripts = sorted(p.name for p in archive_dir.glob('*.py'))
        missing_archived = [
            f'tools/archive/{name}'
            for name in archived_scripts
            if f'tools/archive/{name}' not in readme_text
        ]
        self.assertEqual(missing_archived, [])


if __name__ == '__main__':
    unittest.main()
