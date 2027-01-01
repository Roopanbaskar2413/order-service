"""Which other files of the repo a file calls into, so a page lists those too.

Python and relative JavaScript/TypeScript imports, one step only.
"""

import ast
import posixpath
import re
from pathlib import Path

from scribe.facts import parsed

JS = (".js", ".jsx", ".ts", ".tsx", ".vue", ".svelte")
JS_IMPORT = re.compile(r"""(?:from\s+|import\s*\(?\s*|require\(\s*)['"](\.{1,2}/[^'"]+)['"]""")
LIMIT = 40


def _python(path: str, source: str, known: set[str]) -> list[str]:
    tree = parsed(source)
    if tree is None:
        return []

    def find(module: str) -> str:
        base = module.replace(".", "/")
        # Also try under the importer's own top folder, for code kept in src/ or backend/.
        for root in ("", "src/", path.split("/")[0] + "/"):
            if f"{root}{base}.py" in known:
                return f"{root}{base}.py"
        return ""

    found = []
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            found += [find(a.name) for a in node.names]
        elif isinstance(node, ast.ImportFrom):
            module = node.module or ""
            if node.level:
                parts = path.split("/")[: -node.level]
                module = ".".join(parts + ([module] if module else []))
            for alias in node.names:
                # "from a.b import c": c may be a file of its own, or a name inside a/b.py.
                found.append(find(f"{module}.{alias.name}") or find(module))
    return found


def _javascript(path: str, source: str, known: set[str]) -> list[str]:
    found = []
    for target in JS_IMPORT.findall(source):
        base = posixpath.normpath(posixpath.join(posixpath.dirname(path), target))
        names = [base] + [base + end for end in JS] + [f"{base}/index{end}" for end in JS]
        found += [n for n in names if n in known][:1]
    return found


def with_imports(files: list[str], known: list[str]) -> list[str]:
    """The files given, followed by the repo files they import."""
    known_set, result = set(known), list(files)
    for path in files:
        finder = _python if path.endswith(".py") else _javascript if path.endswith(JS) else None
        if finder is None:
            continue
        source = Path(path).read_text(errors="replace")
        for other in finder(path, source, known_set):
            if other and other not in result:
                result.append(other)
    return result[:max(LIMIT, len(files))]
