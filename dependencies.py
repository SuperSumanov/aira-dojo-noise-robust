"""Conservative static *submission* evidence. Never import a submitted module."""
import ast
from collections import deque


def _imports(tree, path):
    package = path.split("/")[:-1]
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for name in node.names:
                yield name.name.split(".")
        elif isinstance(node, ast.ImportFrom):
            if node.level > len(package):
                continue
            prefix = package[:len(package)-node.level+1] if node.level else []
            parts = prefix + (node.module.split(".") if node.module else [])
            yield parts
            for name in node.names:
                if name.name != "*":
                    yield parts + [name.name]
        elif isinstance(node, ast.Call) and node.args and isinstance(node.args[0], ast.Constant):
            func = node.func
            if (isinstance(func, ast.Name) and func.id == "__import__" or
                    isinstance(func, ast.Attribute) and func.attr == "import_module"):
                name = node.args[0].value
                if isinstance(name, str) and name and all(p.isidentifier() for p in name.split(".")):
                    yield name.split(".")


def _modules(parts, files):
    for i in range(1, len(parts)+1):
        prefix = "/".join(parts[:i])
        if prefix+"/__init__.py" in files:
            yield prefix+"/__init__.py"
        elif prefix+".py" in files:
            yield prefix+".py"
            break


def _unused_scalar(node, used):
    # Only a deliberately narrow, side-effect-free case. This is NOT dead-code analysis.
    return (isinstance(node, ast.Assign) and len(node.targets)==1
            and isinstance(node.targets[0],ast.Name) and node.targets[0].id not in used
            and isinstance(node.value,ast.Constant))


def relevant(files, read_source, digest):
    """Static import closure plus literal cfg reads. No dynamic execution or module discovery."""
    pending = deque(["solution.py"])
    seen, trees, active, used = set(), {}, {}, set()
    settings = {"epochs", "lr", "threshold", "width"}
    while pending:
        key = pending.popleft()
        if key in seen or key not in files:
            continue
        seen.add(key)
        try:
            tree = ast.parse(read_source(key))
        except (SyntaxError, ValueError, RecursionError):
            active[key] = {"invalid":files[key][0]}
            continue
        trees[key] = tree
        for name in _imports(tree,key):
            pending.extend(x for x in _modules(name, files) if x not in seen)
        for n in ast.walk(tree):
            if isinstance(n,ast.Name) and isinstance(n.ctx,ast.Load):
                used.add(n.id)
            elif isinstance(n,ast.Attribute):
                used.add(n.attr)
            elif isinstance(n,ast.ImportFrom):
                used.update(x.name for x in n.names)
            elif isinstance(n,ast.Subscript) and isinstance(n.value,ast.Name) and n.value.id=="cfg":
                if isinstance(n.slice,ast.Constant) and isinstance(n.slice.value,str):
                    settings.add(n.slice.value)
            elif (isinstance(n,ast.Call) and isinstance(n.func,ast.Attribute) and n.func.attr=="get"
                  and isinstance(n.func.value,ast.Name) and n.func.value.id=="cfg" and n.args
                  and isinstance(n.args[0],ast.Constant) and isinstance(n.args[0].value,str)):
                settings.add(n.args[0].value)
    for key, tree in trees.items():
        tree.body = [n for n in tree.body if not _unused_scalar(n,used)]
        try:
            active[key] = digest(ast.dump(tree))
        except RecursionError:
            active[key] = {"deep":files[key][0]}
    return active, sorted(settings)
