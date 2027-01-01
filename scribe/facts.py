"""What the code itself says about failures, and checks of the model's words against it.

The model is good at plain words and bad at exact ones: it names the wrong error, or
merges two cases into one. So the names and messages in "Refused or fails when" are
read from the code by this file, and the model only says what they mean.
"""

from __future__ import annotations

import ast
import re
from dataclasses import dataclass

# "ValueError", "QueryTimeout", "HTTPException": a claim that names one must be right.
ERROR_NAME = re.compile(r"\b[A-Z]\w*?[a-zA-Z](?:Error|Exception|Timeout|Exit)\b")
NUMBER = re.compile(r"(?<![\w.])\d+(?:\.\d+)?(?![\w.]*\w)")
UNCONFIRMED = "(not confirmed in the code)"


@dataclass(frozen=True)
class Refusal:
    file: str
    function: str
    error: str  # "ValueError", "HTTPException 404"
    message: str  # as written in the code, or ""
    when: str  # the condition around it, as written in the code, or ""

    def line(self, words: str) -> str:
        """The page line. Only `words` is the model's; the rest is read from the code."""
        message = f' "{self.message}"' if self.message else ""
        where = f"{self.function}, {self.file}" if self.function else self.file
        return f"- {words or self.plain()}: `{self.error}`{message} ({where})"

    def plain(self) -> str:
        return f"When `{self.when}`" if self.when else "In some cases"


REFERENCE = re.compile(r': `([^`]+)`(?: "([^"]*)")? \((?:[\w.]+, )?([\w./-]+\.\w+)\)\s*$')


def tidy(text: str, limit: int = 120) -> str:
    """Code shown inside a page: one line, nothing that could pass for markup."""
    text = " ".join(str(text).split()).replace("`", "'").replace('"', "'").replace("<!--", "<! --")
    return text if len(text) <= limit else text[: limit - 1] + "…"


# --- reading refusals from code ----------------------------------------------


def _text_of(node) -> str:
    if node is None:
        return ""
    if isinstance(node, ast.Constant):
        return str(node.value)
    if isinstance(node, ast.JoinedStr):
        return "".join(
            str(part.value) if isinstance(part, ast.Constant) else "{" + ast.unparse(part.value) + "}"
            for part in node.values
        )
    return ""


def parsed(source: str):
    """The syntax tree, or None. Newer Python than the one running Scribe is tried too."""
    newer = re.sub(r"(?m)^(\s*except\*?\s+)([\w.]+(?:\s*,\s*[\w.]+)+)(\s*:)", r"\1(\2)\3", source)
    for text in (source, newer):
        try:
            return ast.parse(text)
        except (SyntaxError, ValueError):
            pass
    return None


_PY_RAISE = re.compile(r"""^\s*raise\s+([A-Za-z_][\w.]*)\s*(?:\(\s*(?:f?(['"])(.*?)\2)?|$|from\b)""")


def _python_by_line(path: str, source: str) -> list[Refusal]:
    """For a file that can't be parsed: less exact, but nothing goes unlisted."""
    found, lines = [], source.split("\n")
    for number, line in enumerate(lines):
        match = _PY_RAISE.match(line)
        if not match or not match.group(1).split(".")[-1][:1].isupper():
            continue
        depth = len(line) - len(line.lstrip())
        when = next((re.sub(r"^\s*(?:el)?if\s+(.*):\s*$", r"\1", l) for l in reversed(lines[:number])
                     if re.match(r"\s*(?:el)?if\s.*:\s*$", l) and len(l) - len(l.lstrip()) < depth), "")
        if match.group(1) != "NotImplementedError":
            found.append(Refusal(path, "", match.group(1), tidy(match.group(3) or ""), tidy(when)))
    return found


def _python(path: str, source: str) -> list[Refusal]:
    tree = parsed(source)
    if tree is None:
        return _python_by_line(path, source)
    # `unauthorized = HTTPException(...)` then `raise unauthorized`.
    named = {
        target.id: node.value
        for node in ast.walk(tree)
        if isinstance(node, ast.Assign) and isinstance(node.value, ast.Call)
        for target in node.targets
        if isinstance(target, ast.Name)
    }
    found: list[Refusal] = []

    def read(node: ast.Raise, function: str, when: str, caught: set) -> None:
        exc = node.exc
        if exc is None:
            return
        if isinstance(exc, ast.Name):
            if exc.id in caught:
                return
            exc = named.get(exc.id, exc)
        if not isinstance(exc, ast.Call):
            if ast.unparse(exc) != "NotImplementedError":
                found.append(Refusal(path, function, tidy(ast.unparse(exc), 60), "", tidy(when)))
            return
        name = ast.unparse(exc.func)
        keywords = {k.arg: k.value for k in exc.keywords}
        first = exc.args[0] if exc.args else None
        if name.endswith("HTTPException"):
            status = keywords.get("status_code", first)
            code = ast.unparse(status) if status is not None else ""
            number = re.search(r"(?<!\d)[1-5]\d\d(?!\d)", code)
            name = f"HTTPException {number.group(0) if number else code}".strip()
            detail = keywords.get("detail", exc.args[1] if len(exc.args) > 1 else None)
        else:
            detail = first
        message = _text_of(detail)
        if name == "NotImplementedError":  # a method a subclass fills in, not a refusal
            return
        found.append(Refusal(path, function, tidy(name, 60), tidy(message), tidy(when)))

    def walk(node, function: str, when: str, caught: set) -> None:
        if isinstance(node, ast.Raise):
            read(node, function, when, caught)
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            function, when = node.name, ""
        if isinstance(node, ast.If):
            test = ast.unparse(node.test)
            for child in node.body:
                walk(child, function, test, caught)
            for child in node.orelse:
                walk(child, function, f"not ({test})", caught)
            return
        if isinstance(node, ast.ExceptHandler):
            kind = ast.unparse(node.type) if node.type else "anything"
            when = f"{kind} is caught"
            caught = caught | ({node.name} if node.name else set())
        for child in ast.iter_child_nodes(node):
            walk(child, function, when, caught)

    walk(tree, "", "", set())
    return found


_JS_THROW = re.compile(r"""\bthrow\s+new\s+(\w+)\(\s*(?:(['"`])(.*?)\2)?""")
_JS_STATUS = re.compile(r"""\.status\(\s*([45]\d\d)\s*\)(?:.*?(?:error|message)\s*:\s*(['"`])(.*?)\2)?""")


def _condition(line: str) -> str:
    """What is between the brackets of the `if (...)` on this line."""
    start = re.search(r"\bif\s*\(", line)
    if not start:
        return ""
    depth = 1
    for at in range(start.end(), len(line)):
        depth += {"(": 1, ")": -1}.get(line[at], 0)
        if not depth:
            return line[start.end():at]
    return ""


def _javascript(path: str, source: str) -> list[Refusal]:
    found, lines = [], source.split("\n")
    for number, line in enumerate(lines):
        if line.lstrip().startswith(("//", "*")):
            continue
        thrown, status = _JS_THROW.search(line), _JS_STATUS.search(line)
        if not thrown and not status:
            continue
        near = next((l.strip() for l in reversed(lines[max(number - 4, 0):number + 1])
                     if re.search(r"\bif\s*\(", l)), "")
        when = _condition(near)
        if thrown:
            name, message = thrown.group(1), thrown.group(3) or ""
        else:
            name, message = f"status {status.group(1)}", status.group(3) or ""
        found.append(Refusal(path, "", name, tidy(message), tidy(when)))
    return found


def refusals(path: str, source: str) -> list[Refusal]:
    """Every place this file turns a request down, for the languages read here."""
    if path.endswith(".py"):
        return _python(path, source)
    if path.endswith((".js", ".jsx", ".ts", ".tsx", ".vue", ".svelte")):
        return _javascript(path, source)
    return []


# --- checking words against code ---------------------------------------------


def squash(text: str) -> str:
    return " ".join(str(text).split())


def in_code(quote: object, sources: str) -> bool:
    """Is this really a line (or part of one) of the code that was sent?"""
    part = squash(quote)
    return len(part) >= 6 and any(part in squash(line) for line in sources.split("\n"))


def invented(claim: str, sources: str) -> list[str]:
    """Error names and numbers in a claim that appear nowhere in the code."""
    names = [n for n in ERROR_NAME.findall(claim) if not re.search(rf"\b{n}\b", sources)]
    known = {n for n in NUMBER.findall(sources.replace("_", ""))}
    known |= set(re.findall(r"HTTP_(\d{3})", sources))
    for low, high in re.findall(r"\brange\(\s*(\d+)\s*,\s*(\d+)\s*\)", sources):
        known |= {str(int(high) - int(low)), str(int(high) - 1)}  # range(1, 301) makes 300
    # 0 and 1 are too often just words ("one page", "1 of them") to hold against a claim.
    return names + [n for n in NUMBER.findall(claim) if n not in known and n not in ("0", "1")]


def names_not_shown(line: str, shown: str) -> list[str]:
    """Error names and numbers a new line states that the text it is based on doesn't."""
    known = set(NUMBER.findall(shown.replace("_", " "))) | set(re.findall(r"HTTP_(\d{3})", shown))
    return ([n for n in ERROR_NAME.findall(line) if n not in shown]
            + [n for n in NUMBER.findall(line) if n not in known and n not in ("0", "1")])


def gone(page_text: str, diffs: dict[str, str]) -> list[tuple[str, str, str]]:
    """(error, message, file) a page still lists although this change took it out."""
    found = []
    for line in page_text.split("\n"):
        match = REFERENCE.search(line)
        if not match:
            continue
        error, message, path = match.group(1), match.group(2) or "", match.group(3)
        if path not in diffs:
            continue
        removed, added = (
            tidy(" ".join(l[1:] for l in diffs[path].split("\n") if l[:1] == sign and l[:3] != sign * 3), 10**9)
            for sign in "-+"
        )
        # A long message may be split over lines in the code, so compare its start.
        mark = message.split("{")[0].rstrip("…")[:30] if message else error.split()[0]
        if len(mark) < 5:
            mark = error.split()[0]
        if mark in removed and mark not in added:
            found.append((error, message, path))
    return found
