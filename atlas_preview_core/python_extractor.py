"""Extract Python structure from admitted source text using only the standard AST."""

import ast
from collections import defaultdict
from dataclasses import dataclass, field
from hashlib import sha256
from pathlib import PurePosixPath


def _hash(text):
    return sha256(text.encode("utf-8")).hexdigest()


def _first_doc_line(node, limit=160):
    doc = ast.get_docstring(node, clean=True)
    if not doc:
        return None
    for line in doc.splitlines():
        text = " ".join(line.split())
        if text:
            return text if len(text) <= limit else text[:limit - 1].rstrip() + "…"
    return None


def _name_parts(node):
    if isinstance(node, ast.Name):
        return (node.id,)
    if isinstance(node, ast.Attribute):
        parent = _name_parts(node.value)
        if parent:
            return (*parent, node.attr)
    return ()


def _argument_name(argument):
    annotation = ".".join(_name_parts(argument.annotation))
    return f"{argument.arg}: {annotation}" if annotation else argument.arg


def _signature(node):
    args = node.args
    positional = args.posonlyargs + args.args
    first_default = len(positional) - len(args.defaults)
    items = []
    for i, arg in enumerate(positional):
        items.append(_argument_name(arg) + ("=..." if i >= first_default else ""))
        if i + 1 == len(args.posonlyargs):
            items.append("/")
    if args.vararg:
        items.append("*" + _argument_name(args.vararg))
    elif args.kwonlyargs:
        items.append("*")
    for arg, default in zip(args.kwonlyargs, args.kw_defaults):
        items.append(_argument_name(arg) + ("=..." if default is not None else ""))
    if args.kwarg:
        items.append("**" + _argument_name(args.kwarg))
    return_type = ".".join(_name_parts(node.returns))
    suffix = f" -> {return_type}" if return_type else ""
    return f"{node.name}({', '.join(items)}){suffix}"


@dataclass(frozen=True, slots=True)
class _Ref:
    kind: str
    name: str = ""
    member: str = ""


_UNRESOLVED = {reason: _Ref("unresolved", reason)
               for reason in ("unresolved", "ambiguous", "unsupported")}


def _unresolved(reason="unresolved"):
    return _UNRESOLVED[reason]


@dataclass
class _Scope:
    node: dict
    parent: "_Scope | None" = None
    bindings: dict = field(default_factory=lambda: defaultdict(dict))
    imports: list = field(default_factory=list)
    loads: list = field(default_factory=list)
    calls: list = field(default_factory=list)
    subscripts: list = field(default_factory=list)
    decorators: list = field(default_factory=list)
    borrowed: set = field(default_factory=set)
    globals: set = field(default_factory=set)
    star_import: bool = False

    def bind(self, name, reference, line):
        locations = self.bindings[name]
        locations.setdefault(reference, line)


class _File(ast.NodeVisitor):
    _visitors = {}

    def __init__(self, path, text):
        parts = PurePosixPath(path).with_suffix("").parts
        package = parts[:-1]
        self.module_name = ".".join(package if parts[-1] == "__init__" else parts)
        self.package = package
        self.path = path
        self.root = _Scope(self._node("<module>", "<module>", "module", 1,
                                     max(1, len(text.splitlines())), _hash(text)))
        self.scope = self.root
        self.scopes = [self.root]
        self.qualified_counts = defaultdict(int)
        self.root_variables = {}
        self.explicit_exports = None
        self.parse_error = None
        try:
            tree = ast.parse(text, filename=path)
        except SyntaxError as error:
            self.parse_error = max(1, error.lineno or 1)
        else:
            doc = _first_doc_line(tree)
            if doc:
                self.root.node["doc"] = doc
            self.visit(tree)

    def visit(self, node):
        # This visitor only sees standard ast.parse nodes. Resolve each node
        # type's visitor once instead of constructing the name at every visit.
        kind = type(node)
        try:
            method = self._visitors[kind]
        except KeyError:
            method = getattr(_File, "visit_" + kind.__name__, _File.generic_visit)
            self._visitors[kind] = method
        return method(self, node)

    def generic_visit(self, node):
        for field_name in node._fields:
            value = getattr(node, field_name, None)
            if isinstance(value, list):
                for item in value:
                    if isinstance(item, ast.AST):
                        self.visit(item)
            elif isinstance(value, ast.AST) and value._fields:
                # Context and operator tokens have no visitor or children.
                self.visit(value)

    def visit_Constant(self, node):
        # ast.parse constants contain Python scalars, not child AST nodes.
        pass

    def _node(self, name, qualified, kind, start, end, fingerprint):
        return dict(
            id=f"{self.path}#{qualified}",
            path=self.path,
            name=name,
            qualifiedName=qualified,
            kind=kind,
            language="python",
            startLine=start,
            endLine=end,
            fingerprint=fingerprint,
            exported=False,
            effects=[],
        )

    def _definition(self, node, kind):
        parent = self.scope
        prefix = "" if parent is self.root else parent.node["qualifiedName"] + "."
        qualified = prefix + node.name
        entry = self._node(node.name, qualified, kind, node.lineno, node.end_lineno,
                           _hash(ast.dump(node)))
        if kind in {"function", "method"}:
            entry["signature"] = _signature(node)
        doc = _first_doc_line(node)
        if doc:
            entry["doc"] = doc
        scope = self._register(entry, parent, node.decorator_list)
        parent.bind(node.name, _Ref("symbol", entry["id"]), node.lineno)
        return scope

    def _register(self, entry, parent, decorators=()):
        qualified = entry["qualifiedName"]
        self.qualified_counts[qualified] += 1
        if self.qualified_counts[qualified] > 1:
            entry["id"] += f"@{self.qualified_counts[qualified]}"
        scope = _Scope(entry, parent, decorators=list(decorators))
        self.scopes.append(scope)
        return scope

    def visit_ClassDef(self, node):
        self._visit_definition_body(node, self._definition(node, "class"))

    def visit_FunctionDef(self, node):
        in_class = self.scope.node["kind"] == "class"
        scope = self._definition(node, "method" if in_class else "function")
        args = node.args
        positional = args.posonlyargs + args.args
        is_static = any(_name_parts(decorator) == ("staticmethod",)
                        for decorator in node.decorator_list)
        receiver = positional[0].arg if in_class and not is_static and positional else None
        for arg in positional + args.kwonlyargs + [args.vararg, args.kwarg]:
            if arg is not None:
                reference = (_Ref("receiver", self.scope.node["id"])
                             if arg.arg == receiver else _unresolved())
                scope.bind(arg.arg, reference, node.lineno)
        self._visit_definition_body(node, scope)

    visit_AsyncFunctionDef = visit_FunctionDef

    def _visit_definition_body(self, node, scope):
        previous = self.scope
        self.scope = scope
        try:
            for statement in node.body:
                self.visit(statement)
        finally:
            self.scope = previous

    def visit_Import(self, node):
        for alias in node.names:
            bound = alias.asname or alias.name.split(".")[0]
            reference = _Ref("module", alias.name if alias.asname else bound)
            self.scope.bind(bound, reference, node.lineno)
            self.scope.imports.append((_Ref("module", alias.name), alias.name, node.lineno))

    def visit_ImportFrom(self, node):
        module = node.module or ""
        if node.level:
            if node.level > len(self.package):
                module = None
            else:
                base = self.package[:len(self.package) - node.level + 1]
                module = ".".join((*base, *module.split("."))) if module else ".".join(base)
        for alias in node.names:
            reference = _Ref("member", module, alias.name) if module is not None else _unresolved()
            visible_name = f"{'.' * node.level}{node.module or ''}:{alias.name}"
            self.scope.imports.append((reference, visible_name, node.lineno))
            if alias.name == "*":
                self.scope.star_import = True
            else:
                self.scope.bind(alias.asname or alias.name, reference, node.lineno)

    def visit_Name(self, node):
        if isinstance(node.ctx, (ast.Store, ast.Del)):
            self.scope.bind(node.id, _unresolved(), node.lineno)
        elif isinstance(node.ctx, ast.Load):
            self.scope.loads.append(node)

    def visit_Attribute(self, node):
        if isinstance(node.ctx, ast.Load) and _name_parts(node):
            self.scope.loads.append(node)
        self.generic_visit(node)

    def visit_Global(self, node):
        if self.scope is not self.root:
            self.scope.borrowed.update(node.names)

            self.scope.globals.update(node.names)

    def visit_Nonlocal(self, node):
        self.scope.borrowed.update(node.names)

    def visit_ExceptHandler(self, node):
        if node.name is not None:
            self.scope.bind(node.name, _unresolved(), node.lineno)
        self.generic_visit(node)

    def visit_Assign(self, node):
        for target in node.targets:
            self._assign(target, node.value)
        self.visit(node.value)

    def visit_AnnAssign(self, node):
        self._assign(node.target, node.value)
        if node.value is not None:
            self.visit(node.value)

    def _assign(self, target, value):
        if isinstance(target, ast.Name):
            constructor = _name_parts(value.func) if isinstance(value, ast.Call) else ()
            constructor = ".".join(constructor)
            if self.scope is self.root and target.id == "__all__":
                self._read_explicit_exports(value)
            if self.scope is self.root and target.id != "__all__" and value is not None:
                existing = self.root_variables.get(target.id)
                if existing is None:
                    entry = self._node(target.id, target.id, "variable", target.lineno, value.end_lineno,
                                       _hash(ast.dump(value)))
                    self._register(entry, self.root)
                    self.root_variables[target.id] = entry
                else:
                    entry = existing
                    entry["fingerprint"] = _hash(entry["fingerprint"] + "\0" + ast.dump(value))
                reference = _Ref("data", entry["id"], constructor)
            else:
                reference = _Ref("constructor", constructor) if constructor else _unresolved()
            self.scope.bind(target.id, reference, target.lineno)
        else:
            self.visit(target)

    def _read_explicit_exports(self, value):
        if isinstance(value, (ast.List, ast.Tuple)) and all(
            isinstance(item, ast.Constant) and type(item.value) is str for item in value.elts
        ):
            self.explicit_exports = {item.value for item in value.elts}
        else:
            self.explicit_exports = None

    def visit_Call(self, node):
        self.scope.calls.append(node)
        self.generic_visit(node)

    def visit_Subscript(self, node):
        if isinstance(node.ctx, ast.Load):
            self.scope.subscripts.append(node)
        self.generic_visit(node)

    def _visit_dynamic_scope(self, node):
        # A lambda/comprehension can shadow names. Keep its calls visible
        # without attributing them to names in the enclosing scope.
        for child in ast.walk(node):
            if isinstance(child, ast.Call):
                self.scope.calls.append(("dynamic", child))

    visit_Lambda = _visit_dynamic_scope
    visit_ListComp = _visit_dynamic_scope
    visit_SetComp = _visit_dynamic_scope
    visit_DictComp = _visit_dynamic_scope
    visit_GeneratorExp = _visit_dynamic_scope

    def visit_MatchAs(self, node):
        if node.name:
            self.scope.bind(node.name, _unresolved(), node.lineno)
        self.generic_visit(node)

    visit_MatchStar = visit_MatchAs


_CONSTRUCTORS = {
    "pathlib.Path", "pathlib.PosixPath", "pathlib.WindowsPath", "fastapi.FastAPI",
    "fastapi.APIRouter", "flask.Flask", "flask.Blueprint", "starlette.routing.Router",
    "mcp.server.fastmcp.FastMCP", "fastmcp.FastMCP", "typer.Typer", "click.Group",
    "sqlite3.connect", "requests.Session", "httpx.Client", "httpx.AsyncClient",
}
_ROUTERS = {"fastapi.FastAPI", "fastapi.APIRouter", "flask.Flask", "flask.Blueprint",
            "starlette.routing.Router"}
_HTTP_METHODS = {"get", "post", "put", "patch", "delete", "head", "options", "route",
                 "api_route", "websocket"}
_NETWORK_CLIENTS = {"requests", "requests.Session", "httpx", "httpx.Client",
                    "httpx.AsyncClient"}
_CREDENTIAL_WORDS = {"KEY", "TOKEN", "PASSWORD", "PASSWD", "SECRET", "CREDENTIAL",
                     "CREDENTIALS", "DSN"}


class _Catalog:
    def __init__(self, files):
        self.modules = defaultdict(list)
        self.namespaces = set()
        self.scopes = {}
        self.dependencies = set()

        def register(mod_name, parsed):
            if not mod_name:
                return
            bucket = self.modules[mod_name]
            if parsed not in bucket:
                bucket.append(parsed)
            parts = mod_name.split(".")
            self.namespaces.update(".".join(parts[:i]) for i in range(1, len(parts)))

        # Detect sub-project Python import roots (e.g., `atlas-core/`, `atlas-mcp/`, `src/`):
        # any parent directory that has no `__init__.py` itself but directly contains a package
        # (`<root>/<pkg>/__init__.py`) acts as an import root in monorepos and src-layouts.
        init_dirs = {
            PurePosixPath(parsed.path).parent
            for parsed in files
            if PurePosixPath(parsed.path).name == "__init__.py"
        }
        import_roots = {
            pkg_dir.parent
            for pkg_dir in init_dirs
            if pkg_dir != PurePosixPath(".") and pkg_dir.parent not in init_dirs and pkg_dir.parent != PurePosixPath(".")
        }

        for parsed in files:
            register(parsed.module_name, parsed)
            file_path = PurePosixPath(parsed.path)
            for root_dir in import_roots:
                try:
                    rel = file_path.relative_to(root_dir)
                except ValueError:
                    continue
                parts = rel.with_suffix("").parts
                if not parts:
                    continue
                alias = ".".join(parts[:-1] if parts[-1] == "__init__" else parts)
                if alias and alias != parsed.module_name:
                    register(alias, parsed)
            self.scopes.update((scope.node["id"], scope) for scope in parsed.scopes)

    def dependency_stamp(self, name):
        return tuple(self.modules.get(name, ())), name in self.namespaces

    def _module(self, name):
        self.dependencies.add(name)
        matches = self.modules.get(name, ())
        if len(matches) > 1:
            return _unresolved("ambiguous")
        if matches or name in self.namespaces:
            return _Ref("project_module", name)
        return _Ref("external", name)

    def _bound(self, scope, name, line, visited):
        table = scope.bindings.get(name)
        if table is None:
            return None
        if scope.star_import or name in scope.borrowed or len(table) != 1:
            return _unresolved("ambiguous")
        ref, definition_line = next(iter(table.items()))
        if line is not None and definition_line > line:
            return _unresolved()
        key = (scope.node["id"], name)
        if key in visited:
            return _unresolved("ambiguous")
        return self._reference(ref, scope, definition_line, visited | {key})

    def _lookup(self, scope, name, line, visited):
        borrowed = name in scope.borrowed and name not in scope.globals
        while scope is not None:
            value = self._bound(scope, name, line, visited)
            if value is not None:
                return value
            if name in scope.globals:
                while scope.parent is not None:
                    scope = scope.parent
            else:
                scope = scope.parent
                while scope is not None and (
                    scope.node["kind"] == "class"
                    or scope.parent is None and borrowed
                ):
                    scope = scope.parent
            line = None
        if name == "open" and not borrowed:
            return _Ref("external", "builtins.open")
        return _unresolved()

    def _member(self, base, name, visited):
        if base.kind == "project_module":
            files = self.modules.get(base.name, ())
            ref = self._bound(files[0].root, name, None, visited) if files else None
            submodule = self._module(f"{base.name}.{name}")
            if submodule.kind != "external":
                if ref and ref != submodule:
                    return _unresolved("ambiguous")
                return submodule
            return ref or _unresolved()
        if base.kind in {"receiver", "symbol"}:
            scope = self.scopes[base.name]
            if scope.node["kind"] == "class":
                return self._bound(scope, name, None, visited) or _unresolved()
        if base.kind in {"external", "external_instance"}:
            return _Ref("external", f"{base.name}.{name}")
        if base.kind == "unresolved":
            return base
        return _unresolved()

    def _instance(self, base):
        if base.kind == "external" and base.name in _CONSTRUCTORS:
            return _Ref("external_instance", base.name)
        return _unresolved()

    def _reference(self, ref, scope, line, visited):
        if ref.kind == "module":
            return self._module(ref.name)
        if ref.kind == "member":
            return self._member(self._module(ref.name), ref.member, visited)
        constructor = ref.member if ref.kind == "data" else ref.name if ref.kind == "constructor" else ""
        if constructor:
            first, *rest = constructor.split(".")
            base = self._lookup(scope, first, line, visited)
            for name in rest:
                base = self._member(base, name, visited)
            instance = self._instance(base)
            if ref.kind == "constructor":
                return instance
            if instance.kind == "external_instance":
                return _Ref(instance.kind, instance.name, ref.name)
        return ref

    def expression(self, expr, scope, line):
        if isinstance(expr, ast.Name):
            return self._lookup(scope, expr.id, line, set())
        if isinstance(expr, ast.Attribute):
            return self._member(self.expression(expr.value, scope, line), expr.attr, set())
        if isinstance(expr, ast.Call):
            return self._instance(self.expression(expr.func, scope, line))
        return _unresolved("unsupported")

    @staticmethod
    def data_target(ref):
        if ref.kind == "data":
            return ref.name
        if ref.kind == "external_instance" and ref.member:
            return ref.member
        return None

    def _target(self, ref, kind):
        if kind == "import" and (data := self.data_target(ref)) is not None:
            return data
        if ref.kind == "symbol":
            return ref.name
        if ref.kind == "project_module" and ref.name in self.modules:
            return self.modules[ref.name][0].root.node["id"]
        return None

    def add_reference(self, edges, unresolved, scope, ref, name, kind, line):
        common = dict(source=scope.node["id"], kind=kind, path=scope.node["path"], line=line)
        target = self._target(ref, kind)
        if target is not None:
            edges.append(dict(common, target=target))
        else:
            reason = ref.name if ref.kind == "unresolved" else ref.kind
            if reason not in {"external", "ambiguous", "unsupported"}:
                reason = "unresolved"
            unresolved.append(dict(common, name=name, reason=reason))

    def import_ref(self, ref, scope, line):
        return self._reference(ref, scope, line, set())


def _literal_string(node):
    return node.value if isinstance(node, ast.Constant) and isinstance(node.value, str) else None


def _credential_key(node):
    literal = _literal_string(node)
    return literal is not None and any(
        word in _CREDENTIAL_WORDS for word in literal.upper().replace("-", "_").split("_")
    )


def _file_mode(call, method):
    mode = next((item.value for item in call.keywords if item.arg == "mode"), None)
    position = 1 if method == "builtins.open" else 0
    if mode is None and len(call.args) > position:
        mode = call.args[position]
    mode = "r" if mode is None else _literal_string(mode)
    if mode is None:
        return set()
    effects = set()
    if "r" in mode or "+" in mode:
        effects.add("file_read")
    if any(flag in mode for flag in "wax+"):
        effects.add("file_write")
    return effects


def _effects(name, call):
    owner, _, method = name.rpartition(".")
    if name in {"builtins.open", "pathlib.Path.open", "pathlib.PosixPath.open",
                "pathlib.WindowsPath.open"}:
        return _file_mode(call, name)
    if owner in {"pathlib.Path", "pathlib.PosixPath", "pathlib.WindowsPath"}:
        if method in {"read_text", "read_bytes", "stat", "exists", "iterdir"}:
            return {"file_read"}
        if method in {"write_text", "write_bytes", "touch", "unlink", "mkdir", "rmdir",
                      "rename", "replace", "symlink_to", "hardlink_to"}:
            return {"file_write"}
    if owner == "os" and method in {"stat", "listdir", "scandir", "readlink"}:
        return {"file_read"}
    if owner == "os" and method in {"unlink", "remove", "rename", "replace", "mkdir", "rmdir"}:
        return {"file_write"}
    if name in {"os.getenv", "os.environ.get", "os.environb.get"}:
        return {"credential_read"} if call.args and _credential_key(call.args[0]) else set()
    if owner == "subprocess" and method in {"run", "Popen", "call", "check_call", "check_output"}:
        return {"process"}
    if name in {"os.system", "os.popen", "os.startfile"} or name.startswith(("os.exec", "os.spawn")):
        return {"process"}
    if (owner in _NETWORK_CLIENTS and method in _HTTP_METHODS | {"request", "send"}
            or name in {"urllib.request.urlopen", "urllib.request.urlretrieve", "socket.create_connection"}):
        return {"network"}
    if owner == "sqlite3.connect" and method in {"execute", "executemany", "executescript"} and call.args:
        sql = _literal_string(call.args[0])
        first = sql.lstrip().split(None, 1)[0].upper() if sql and sql.strip() else ""
        if first == "SELECT":
            return {"database_read"}
        if first in {"INSERT", "UPDATE", "DELETE", "REPLACE", "CREATE", "DROP", "ALTER"}:
            return {"database_write"}
    return set()


def _entrypoint(scope, catalog):
    if scope.parent is None:
        return None
    for decorator in scope.decorators:
        call = decorator if isinstance(decorator, ast.Call) else None
        func = decorator.func if call is not None else decorator
        target = catalog.expression(func, scope.parent, decorator.lineno)
        if target.kind != "external":
            continue
        owner, _, method = target.name.rpartition(".")
        label = scope.node["name"]
        if call is not None:
            argument = call.args[0] if call.args else None
            if argument is None:
                argument = next((arg.value for arg in call.keywords if arg.arg in {"name", "path"}), None)
            label = _literal_string(argument) or label
        if owner in _ROUTERS and method in _HTTP_METHODS:
            kind = "http"
        elif owner in {"mcp.server.fastmcp.FastMCP", "fastmcp.FastMCP"} and method == "tool":
            kind = "mcp"
        elif owner in {"click", "click.Group", "typer.Typer"} and method in {"command", "group"}:
            kind = "cli"
        else:
            continue
        return dict(kind=kind, name=label, signature=scope.node["signature"])
    return None


def _unique_sorted(records, sort_key):
    unique = {tuple(sorted(record.items())): record for record in records}
    return sorted(unique.values(), key=sort_key)


def _copy_node(node):
    # These are the only nested values in the Python fact rows.
    copied = dict(node, effects=list(node["effects"]))
    if "entrypoint" in node:
        copied["entrypoint"] = node["entrypoint"].copy()
    return copied


def _call_name(node):
    return ".".join(_name_parts(node)) or "<dynamic call>"


class PythonExtractor:
    """Parse changed Python files, then resolve against the current project catalog."""

    def __init__(self):
        self._cache = {}
        self._resolved_cache = {}
        self.parsed_paths = ()
        self.resolved_paths = ()

    def seed_cache(self, source, paths):
        """Copy read-only parse and resolution entries for matching source paths."""
        for path in paths:
            parsed = source._cache.get(path)
            if parsed is None:
                continue
            self._cache[path] = parsed
            resolved = source._resolved_cache.get(path)
            if resolved is not None and resolved[0] is parsed[1]:
                # extract() rechecks the referenced modules against the new catalog.
                self._resolved_cache[path] = resolved

    def extract(self, sources: dict[str, str]) -> dict:
        files = []
        next_cache = {}
        parsed_paths = []
        for path, text in sorted(sources.items()):
            if PurePosixPath(path).suffix.lower() != ".py":
                continue
            prior = self._cache.get(path)
            if prior is None or prior[0] != text:
                prior = (text, _File(path, text))
                parsed_paths.append(path)
            next_cache[path] = prior
            files.append(prior[1])
        self._cache = next_cache
        self.parsed_paths = tuple(parsed_paths)
        catalog = _Catalog(files)
        resolved_cache = {}
        nodes, edges, unresolved = [], [], []
        resolved_paths = []
        for parsed in files:
            previous = self._resolved_cache.get(parsed.path)
            if previous is None or previous[0] is not parsed or any(
                catalog.dependency_stamp(name) != stamp for name, stamp in previous[1].items()
            ):
                catalog.dependencies.clear()
                facts = self._resolve_file(parsed, catalog)
                dependencies = {name: catalog.dependency_stamp(name) for name in catalog.dependencies}
                previous = (parsed, dependencies, facts)
                resolved_paths.append(parsed.path)
            resolved_cache[parsed.path] = previous
            file_nodes, file_edges, file_unresolved = previous[2]
            nodes.extend(file_nodes)
            edges.extend(file_edges)
            unresolved.extend(file_unresolved)
        self._resolved_cache = resolved_cache
        self.resolved_paths = tuple(resolved_paths)
        ordered_nodes = sorted(nodes, key=lambda node: (node["path"], node["startLine"], node["id"]))
        ordered_edges = _unique_sorted(edges, lambda edge: (
            edge["source"], edge["path"], edge["line"], edge["kind"], edge["target"],
        ))
        ordered_unresolved = _unique_sorted(unresolved, lambda item: (
            item["source"], item["path"], item["line"], item["kind"], item["name"], item["reason"],
        ))
        return {
            "nodes": [_copy_node(node) for node in ordered_nodes],
            "edges": [edge.copy() for edge in ordered_edges],
            "unresolved": [item.copy() for item in ordered_unresolved],
        }

    @staticmethod
    def _resolve_file(parsed, catalog):
        nodes, edges, unresolved = [], [], []
        if parsed.parse_error is not None:
            catalog.add_reference(edges, unresolved, parsed.root, _unresolved("unsupported"),
                                  "<invalid Python syntax>", "call", parsed.parse_error)
        for scope in parsed.scopes:
            node = dict(scope.node)
            effects = set()
            for reference, name, line in scope.imports:
                target = catalog.import_ref(reference, scope, line)
                catalog.add_reference(edges, unresolved, scope, target, name, "import", line)
            for expression in scope.loads:
                target = catalog.expression(expression, scope, expression.lineno)
                data = catalog.data_target(target)
                if data is not None and catalog.scopes[data].node["path"] != node["path"]:
                    catalog.add_reference(edges, unresolved, scope, target, _call_name(expression),
                                          "import", expression.lineno)
            for call in scope.calls:
                if isinstance(call, tuple):
                    target, call = _unresolved("unsupported"), call[1]
                else:
                    target = catalog.expression(call.func, scope, call.lineno)
                catalog.add_reference(edges, unresolved, scope, target, _call_name(call.func),
                                      "call", call.lineno)
                if target.kind == "external":
                    effects.update(_effects(target.name, call))
            for expression in scope.subscripts:
                target = catalog.expression(expression.value, scope, expression.lineno)
                if target.name in {"os.environ", "os.environb"} and _credential_key(expression.slice):
                    effects.add("credential_read")
            entrypoint = _entrypoint(scope, catalog)
            if entrypoint is not None:
                node["entrypoint"] = entrypoint
            if scope.parent is parsed.root:
                names = parsed.explicit_exports
                node["exported"] = (node["name"] in names if names is not None
                                    else not node["name"].startswith("_"))
                if node["exported"]:
                    catalog.add_reference(edges, unresolved, parsed.root,
                                          _Ref("symbol", node["id"]), node["name"],
                                          "export", node["startLine"])
            node["effects"] = sorted(effects)
            nodes.append(node)
        return nodes, edges, unresolved
