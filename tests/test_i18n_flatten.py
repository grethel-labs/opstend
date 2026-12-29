"""A translatable text stays translatable: code that puts one into another text with
an f-string, `+`, `str()` or `join` loses its template, and the reader then gets it in the
language it happened to be written in, inside a sentence of their own (#1056, #1145).
Use `tr` with the text as a parameter, or `i18n.joined`.
"""

import ast
from pathlib import Path

SERVER = Path(__file__).resolve().parent.parent / "src/opstend"
# Not checked yet: zorec/ is being reworked and has its own lines of this kind.
NOT_CHECKED = {"zorec"}
BASE = {"tr", "trn", "joined"}
# Names too common to stand for one function.
TOO_COMMON = {"join", "format", "str", "get"}
FUNCTIONS = (ast.FunctionDef, ast.AsyncFunctionDef)


def name_of(call: ast.Call) -> str:
    f = call.func
    return f.id if isinstance(f, ast.Name) else f.attr if isinstance(f, ast.Attribute) else ""


def translating_functions(trees: list[ast.Module]) -> set[str]:
    """`tr` and every function that returns nothing but translatable texts (or "")."""
    byname: dict[str, list[ast.AST]] = {}
    for tree in trees:
        for node in ast.walk(tree):
            if isinstance(node, FUNCTIONS):
                byname.setdefault(node.name, []).append(node)
    said = set(BASE)

    def returns_said(function: ast.AST) -> bool:
        values = [
            r.value for r in ast.walk(function) if isinstance(r, ast.Return) and r.value is not None
        ]
        calls = [isinstance(v, ast.Call) and name_of(v) in said for v in values]
        return any(calls) and all(
            call or (isinstance(v, ast.Constant) and v.value in ("", None))
            for call, v in zip(calls, values, strict=True)
        )

    while True:
        new = {
            name
            for name, functions in byname.items()
            if name not in said | TOO_COMMON and all(map(returns_said, functions))
        }
        if not new:
            return said
        said |= new


def own_nodes(scope: ast.AST):
    """The nodes of a module or function without those of the functions inside it."""
    stack = list(ast.iter_child_nodes(scope))
    while stack:
        node = stack.pop()
        if not isinstance(node, FUNCTIONS):
            yield node
            stack += ast.iter_child_nodes(node)


def flattened(tree: ast.Module, said: set[str]) -> set[tuple[int, str]]:
    found: set[tuple[int, str]] = set()

    def translated(e: ast.AST, names: set[str]) -> bool:
        match e:
            case ast.Await() | ast.NamedExpr():
                return translated(e.value, names)
            case ast.Call():
                return name_of(e) in said
            case ast.Name():
                return e.id in names
            case ast.Attribute():
                return e.attr == "describe"  # what a step of a plan does (`plan.Command`)
            case ast.IfExp():
                return translated(e.body, names) or translated(e.orelse, names)
            case ast.BoolOp():
                return any(translated(v, names) for v in e.values)
        return False

    for scope in [tree, *(n for n in ast.walk(tree) if isinstance(n, FUNCTIONS))]:
        names: set[str] = set()
        for node in own_nodes(scope):
            if isinstance(node, ast.Assign) and translated(node.value, set()):
                names |= {t.id for t in node.targets if isinstance(t, ast.Name)}
            elif isinstance(node, ast.NamedExpr) and translated(node.value, set()):
                names.add(node.target.id)
        for node in own_nodes(scope):
            parts: list[ast.AST] = []
            match node:
                case ast.Call(func=ast.Name(id="str"), args=[first, *_]):
                    parts = [first]
                case ast.FormattedValue():
                    parts = [node.value]
                case ast.BinOp(op=ast.Add() | ast.Mod()):
                    parts = [node.left, node.right]
                case ast.Call(func=ast.Attribute(attr="join" | "format", value=base)):
                    if ast.unparse(base) != "os.path":
                        parts = [base, *node.args]
                        for arg in node.args:
                            if isinstance(arg, ast.List | ast.Tuple):
                                parts += arg.elts
                            elif isinstance(arg, ast.GeneratorExp | ast.ListComp):
                                parts.append(arg.elt)
            if any(translated(p, names) for p in parts):
                found.add((node.lineno, ast.unparse(node)[:100]))
    return found


def test_the_check_sees_what_loses_a_translation():
    code = """
def why():
    return tr("It failed.")

def f(cmd, x):
    a = why()
    return [f"{cmd.describe}: {x}", "x " + tr("y"), str(a), ", ".join([tr("z")]), tr("{a}", a=a)]
"""
    tree = ast.parse(code)
    assert len(flattened(tree, translating_functions([tree]))) == 4


def test_no_translated_text_is_flattened_into_another_text():
    trees = {
        p: ast.parse(p.read_text()) for p in sorted(SERVER.rglob("*.py")) if p.name != "i18n.py"
    }
    said = translating_functions(list(trees.values()))
    found = [
        f"{path.relative_to(SERVER)}:{line}: {code}"
        for path, tree in trees.items()
        if path.relative_to(SERVER).parts[0] not in NOT_CHECKED
        for line, code in sorted(flattened(tree, said))
    ]
    assert not found, "\n".join(found)
