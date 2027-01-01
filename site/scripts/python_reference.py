"""Writes the Python reference from the package's source, by reading it. Nothing of the package is imported."""
import ast
import json
import re
import shutil
import sys
from pathlib import Path

SITE = Path(__file__).resolve().parent.parent
MODULES = {
    "client": ("Client", "Use the service: start runs, follow them, decide and stop."),
    "tools": ("Tools", "Your functions, offered as tools."),
    "once": ("Once", "Never make a change twice."),
    "errors": ("Errors", "What can go wrong."),
    "results": ("Results", "What the service returns."),
    "service": ("Dashboard and alerts", "A link into the dashboard, and the alerts."),
    "help": ("Help", "The help assistant: send your pages, and pass on what browsers ask."),
}
# Files of the repo that a docstring names, and the page to read instead. One that isn't here fails the build
PAGES = {
    'See docs/api.md, "The service asks back".': "See [The service asks back](/docs/service/tools/).",
    "See docs/help.md.": "See [the help assistant](/docs/help/).",
    "See docs/openapi.json.": "See the [HTTP reference](/docs/service/reference/).",
}
HIDDEN_DUNDERS = re.compile(r"__(?!init__|call__).*__")


def text(docstring):
    """A docstring as Markdown. Outside `code`, < is written so that it isn't read as HTML."""
    if not docstring:
        return []
    for name, page in PAGES.items():
        docstring = docstring.replace(name, page)
    if re.search(r"docs/\S+\.(md|json)", docstring):
        raise SystemExit(f"python reference: a docstring names a file that isn't on the site: {docstring[:100]}")
    parts = docstring.split("`")
    parts[::2] = [part.replace("<", "&lt;") for part in parts[::2]]
    return ["`".join(parts), ""]


def signature(function, name=None, drop_self=False):
    args = ast.parse(f"def f({ast.unparse(function.args)}): pass").body[0].args
    if drop_self:
        (args.posonlyargs or args.args).pop(0)
    inner = ast.unparse(args)
    returns = f" -> {ast.unparse(function.returns)}" if function.returns and function.name != "__init__" else ""
    prefix = "async def " if isinstance(function, ast.AsyncFunctionDef) else "def "
    if name:
        prefix = ""
    line = f"{prefix}{name or function.name}({inner}){returns}"
    if len(line) > 88:  # One argument a line
        parts, depth, part = [], 0, ""
        for letter in inner:
            depth += letter in "([{"
            depth -= letter in ")]}"
            if letter == "," and not depth:
                parts.append(part.strip())
                part = ""
            else:
                part += letter
        parts.append(part.strip())
        line = f"{prefix}{name or function.name}(\n" + "".join(f"    {p},\n" for p in parts) + f"){returns}"
    return ["```python", line, "```", ""]


def functions(body):
    return [node for node in body if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef))]


def describe_class(node):
    bases = [ast.unparse(base) for base in node.bases if not ast.unparse(base).startswith("_")]
    out = [f"## {node.name}", ""]
    if bases:
        out += [f"Is a `{'`, `'.join(bases)}`.", ""]
    out += text(ast.get_docstring(node))
    init = next((f for f in functions(node.body) if f.name == "__init__"), None)
    if init:
        out += signature(init, node.name, drop_self=True) + text(ast.get_docstring(init))
    fields = [item for item in node.body if isinstance(item, ast.AnnAssign) and not ast.unparse(item.target).startswith("_")]
    if fields:
        out += ["```python", *(ast.unparse(field) for field in fields), "```", ""]
    for method in functions(node.body):
        if method.name.startswith("_"):
            continue
        static = any(ast.unparse(d) == "staticmethod" for d in method.decorator_list)
        out += [f"### {node.name}.{method.name}", ""] + signature(method, drop_self=not static) + text(ast.get_docstring(method))
    return out


def public_names(source):
    tree = ast.parse((source / "__init__.py").read_text())
    for node in tree.body:
        if isinstance(node, ast.Assign) and ast.unparse(node.targets[0]) == "__all__":
            return set(ast.literal_eval(node.value))
    raise SystemExit("multipaas/__init__.py has no __all__")


def front(title, description, order):
    return ["---", f"title: {json.dumps(title)}", f"description: {json.dumps(description)}", "editUrl: false",
            "sidebar:", f"  order: {order}", "---", ""]


def main(source, out):
    names = public_names(source)
    found = set()
    shutil.rmtree(out, ignore_errors=True)
    out.mkdir(parents=True)
    index = front("Python reference", "The public names of the multipaas package.", 0)
    for order, (module, (title, about)) in enumerate(MODULES.items(), 1):
        tree = ast.parse((source / f"{module}.py").read_text())
        page = front(title, about, order) + [f"From `multipaas`.", ""] + text(ast.get_docstring(tree))
        here = []
        for node in tree.body:
            if isinstance(node, ast.Assign) and ast.unparse(node.targets[0]) in names:  # A name for several types
                name = ast.unparse(node.targets[0])
                here.append(name)
                page += [f"## {name}", "", "```python", ast.unparse(node), "```", ""]
                continue
            if getattr(node, "name", None) not in names:
                continue
            here.append(node.name)
            if isinstance(node, ast.ClassDef):
                page += describe_class(node)
            else:
                page += [f"## {node.name}", ""] + signature(node) + text(ast.get_docstring(node))
        found.update(here)
        (out / f"{module}.md").write_text("\n".join(page))
        index += [f"- [{title}](/python/reference/{module}/): " + ", ".join(f"`{name}`" for name in here)]
    if names - found:
        raise SystemExit(f"python reference: not found in {', '.join(MODULES)}: {', '.join(sorted(names - found))}")
    (out / "index.md").write_text("\n".join(index) + "\n")
    print(f"python reference: {len(found)} names on {len(MODULES)} pages")


if __name__ == "__main__":
    main(Path(sys.argv[1]) if len(sys.argv) > 1 else SITE.parent / "packages/python/src/multipaas",
         Path(sys.argv[2]) if len(sys.argv) > 2 else SITE / "src/content/docs/python/reference")
