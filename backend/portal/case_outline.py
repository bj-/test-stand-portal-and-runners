"""Описание из текущей ревизии тестов. Здесь нет данных о факте выполнения."""
import ast
import copy
import re

from .case_evidence import address, body, clean


def request_outline(data):
    description = data.get("description") or ""
    if any(label in description for label in ("НЕПОЛНЫЙ ТЕСТ", "AI-ОГРАНИЧЕНИЕ")):
        return None
    notes = [clean(v, 640) for v in re.findall(r"^\*\*(?:Проверяет|Зачем|Шаги):\*\*\s*([^\n]+)", description, re.M)]
    payload = data.get("body")
    template = payload.get("content") if isinstance(payload, dict) else None
    return dict(notes=notes[:8], url=address(data.get("url")),
                template=body(template, template=True) if isinstance(template, str) else None)


def pytest_outline(function):
    """Показываем прямые вызовы и выражения проверок. Не раскрываем строковые литералы."""
    class Literals(ast.NodeTransformer):
        def visit_Constant(self, node):
            return ast.Constant("…") if isinstance(node.value, (str, bytes)) else node

        def visit_JoinedStr(self, node):
            return ast.Constant("…")

    notes = []
    for statement in function.body:
        for node in ast.walk(statement):
            expr = None
            if isinstance(node, ast.Assert):
                expr = node.test
            elif isinstance(node, ast.Expr) and isinstance(node.value, ast.Call):
                expr = node.value
            if expr is None or len(notes) >= 80:
                continue
            # Не менять дерево, по которому считается версия функции.
            value = ast.unparse(Literals().visit(copy.deepcopy(expr)))
            notes.append((node.lineno, ("assert " if isinstance(node, ast.Assert) else "") + value[:240]))
    return dict(notes=[name for _, name in sorted(notes)])
