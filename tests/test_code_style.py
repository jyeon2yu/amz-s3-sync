"""Coding rules for the Lambda code embedded in the templates (ruff cannot read code inside YAML).

Rules (see README "코딩 규칙"):
- ruff (PEP 8 style + pep8-naming) passes
- names are snake_case; module-level constants may be UPPER_SNAKE_CASE
- no single-letter names (except "_")
- the sync Lambda does not use multipart copy
"""
import ast
import re
import shutil
import subprocess

import pytest
import yaml

from conftest import ROOT, _CfnLoader

SNAKE_CASE = re.compile(r"^_?[a-z][a-z0-9_]*$")
UPPER_SNAKE_CASE = re.compile(r"^[A-Z][A-Z0-9_]*$")

INLINE_CODE = [
    ("template.yaml", "SyncFunction"),
    ("template.yaml", "NotifyFunction"),
    ("tools/test-file-generator.yaml", "GeneratorFunction"),
]


def inline_code(template_path, function_name):
    with open(ROOT / template_path, encoding="utf-8") as template_file:
        template = yaml.load(template_file, Loader=_CfnLoader)
    return template["Resources"][function_name]["Properties"]["Code"]["ZipFile"]


def defined_names(tree):
    """(name, is_module_level_constant_candidate) for every name the code defines."""
    module_level = {id(node) for statement in tree.body if isinstance(statement, ast.Assign)
                    for node in ast.walk(statement)}
    for node in ast.walk(tree):
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            yield node.name, False
        elif isinstance(node, ast.arg):
            yield node.arg, False
        elif isinstance(node, ast.Name) and isinstance(node.ctx, ast.Store):
            yield node.id, id(node) in module_level
        elif isinstance(node, ast.ExceptHandler) and node.name:
            yield node.name, False


@pytest.mark.parametrize("template_path, function_name", INLINE_CODE, ids=[name for _, name in INLINE_CODE])
def test_names_follow_snake_case(template_path, function_name):
    tree = ast.parse(inline_code(template_path, function_name))
    for name, module_level in defined_names(tree):
        assert name == "_" or len(name) > 1, f"{function_name}: single-letter name '{name}'"
        allowed = SNAKE_CASE.match(name) or (module_level and UPPER_SNAKE_CASE.match(name))
        assert allowed, f"{function_name}: '{name}' is not snake_case"


@pytest.mark.skipif(shutil.which("ruff") is None, reason="ruff not installed")
@pytest.mark.parametrize("template_path, function_name", INLINE_CODE, ids=[name for _, name in INLINE_CODE])
def test_ruff_passes(tmp_path, template_path, function_name):
    source = tmp_path / f"{function_name}.py"
    source.write_text(inline_code(template_path, function_name), encoding="utf-8")
    result = subprocess.run(["ruff", "check", "--config", str(ROOT / "pyproject.toml"), str(source)],
                            capture_output=True, text=True)
    assert result.returncode == 0, result.stdout


def test_sync_lambda_does_not_use_multipart():
    tree = ast.parse(inline_code("template.yaml", "SyncFunction"))
    imported = {alias.name for node in ast.walk(tree) if isinstance(node, (ast.Import, ast.ImportFrom))
                for alias in node.names}
    called = {node.func.attr for node in ast.walk(tree)
              if isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute)}
    assert "TransferConfig" not in imported
    assert "copy_object" in called
    assert not called & {"copy", "create_multipart_upload", "upload_part_copy", "complete_multipart_upload"}
