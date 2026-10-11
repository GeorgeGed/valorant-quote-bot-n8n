"""Bugs that a green suite cannot see.

Two failures motivate this file, and neither was a logic error:

  * `NameError: name 'streamer' is not defined` in the function the launchd
    agent calls. 705 tests passed. Every one of them called leaf functions
    directly; nothing walked supervisor -> runner -> CLI -> that function.

  * Six concurrency bugs in one day — colliding downloads, colliding
    transcriptions, colliding card writes, lost state updates. Every test
    exercises ONE process, so no test could see any of them.

The checks here are static and cost milliseconds. They do not need fixtures,
network, or a GPU, and they cover the whole module rather than the paths
somebody remembered to test.
"""

from __future__ import annotations

import ast
import builtins
import sys
from pathlib import Path

import pytest

WORKER = Path(__file__).parent
sys.path.insert(0, str(WORKER))

# The modules the unattended path actually runs through.
SERVICE_MODULES = ["live_watch.py", "run_batch.py", "audio.py",
                   "pipeline.py", "substance.py", "editorial.py",
                   "safety.py", "card_polish.py", "watchdog.py"]

BUILTINS = set(dir(builtins)) | {
    # Module-level dunders Python always provides.
    "__file__", "__name__", "__doc__", "__package__", "__spec__",
    "__loader__", "__builtins__", "__debug__",
}


def module_level_names(tree: ast.Module) -> set[str]:
    names: set[str] = set()
    for node in tree.body:
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
            names.add(node.name)
        elif isinstance(node, ast.Assign):
            for t in node.targets:
                names.update(n.id for n in ast.walk(t) if isinstance(n, ast.Name))
        elif isinstance(node, ast.AnnAssign) and isinstance(node.target, ast.Name):
            names.add(node.target.id)
        elif isinstance(node, (ast.Import, ast.ImportFrom)):
            for a in node.names:
                names.add((a.asname or a.name).split(".")[0])
        elif isinstance(node, (ast.Try, ast.If, ast.With)):
            # Conditional imports and try/except ImportError blocks.
            for sub in ast.walk(node):
                if isinstance(sub, (ast.Import, ast.ImportFrom)):
                    for a in sub.names:
                        names.add((a.asname or a.name).split(".")[0])
                elif isinstance(sub, ast.Assign):
                    for t in sub.targets:
                        names.update(n.id for n in ast.walk(t)
                                     if isinstance(n, ast.Name))
    return names


def bound_inside(func: ast.AST) -> set[str]:
    """Every name this function binds: params, assignments, comprehensions."""
    bound: set[str] = set()
    args = getattr(func, "args", None)
    if args:
        for a in (list(args.args) + list(args.posonlyargs) +
                  list(args.kwonlyargs)):
            bound.add(a.arg)
        if args.vararg:
            bound.add(args.vararg.arg)
        if args.kwarg:
            bound.add(args.kwarg.arg)

    for node in ast.walk(func):
        if isinstance(node, ast.Name) and isinstance(node.ctx, (ast.Store, ast.Del)):
            bound.add(node.id)
        elif isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
            bound.add(node.name)
            inner_args = getattr(node, "args", None)
            if inner_args and node is not func:
                for a in (list(inner_args.args) + list(inner_args.posonlyargs) +
                          list(inner_args.kwonlyargs)):
                    bound.add(a.arg)
        elif isinstance(node, (ast.Import, ast.ImportFrom)):
            for a in node.names:
                bound.add((a.asname or a.name).split(".")[0])
        elif isinstance(node, ast.ExceptHandler) and node.name:
            bound.add(node.name)
        elif isinstance(node, ast.Global):
            bound.update(node.names)
        elif isinstance(node, ast.Nonlocal):
            bound.update(node.names)
        elif isinstance(node, (ast.comprehension,)):
            bound.update(n.id for n in ast.walk(node.target)
                         if isinstance(n, ast.Name))
        elif isinstance(node, ast.Lambda):
            for a in (list(node.args.args) + list(node.args.posonlyargs) +
                      list(node.args.kwonlyargs)):
                bound.add(a.arg)
    return bound


@pytest.mark.parametrize("filename", SERVICE_MODULES)
def test_no_function_reads_an_unbound_name(filename):
    """THE regression: a NameError in the service path, invisible to 705 tests.

    Catches a parameter renamed at one call site, a variable used before it is
    threaded through, a helper referenced before it exists.

    Nested functions see their enclosing scopes, so the check walks the
    function stack rather than each function alone — the first version flagged
    nine legitimate closures in card_polish and editorial, which is a checker
    bug, not a code bug.
    """
    path = WORKER / filename
    if not path.exists():
        pytest.skip(f"{filename} not present")

    tree = ast.parse(path.read_text(encoding="utf-8"))
    module_names = module_level_names(tree)
    problems: list[str] = []

    def check(func: ast.AST, enclosing: set[str]) -> None:
        visible = enclosing | bound_inside(func)
        nested = [n for n in ast.walk(func)
                  if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef))
                  and n is not func]
        for node in ast.walk(func):
            if (isinstance(node, ast.Name)
                    and isinstance(node.ctx, ast.Load)
                    and node.id not in visible):
                problems.append(f"{filename}:{node.lineno} "
                                f"{getattr(func, 'name', '<lambda>')}() "
                                f"reads unbound '{node.id}'")
        for sub in nested:
            check(sub, visible)

    # Seed ONLY from module-level definitions. ast.walk(tree) yields nested
    # functions too, and checking one of those in isolation reports every
    # closure variable as unbound — which is what the first version did.
    def top_level_functions(node: ast.AST):
        for child in ast.iter_child_nodes(node):
            if isinstance(child, (ast.FunctionDef, ast.AsyncFunctionDef)):
                yield child
            elif isinstance(child, ast.ClassDef):
                yield from top_level_functions(child)

    for func in top_level_functions(tree):
        check(func, module_names | BUILTINS)

    assert not problems, "\n".join(sorted(set(problems)))


@pytest.mark.parametrize("filename", SERVICE_MODULES)
def test_every_module_parses(filename):
    """A syntax error in a module the agent imports is a silent outage."""
    path = WORKER / filename
    if not path.exists():
        pytest.skip(f"{filename} not present")
    ast.parse(path.read_text(encoding="utf-8"))


def test_state_writes_use_a_private_temp_file():
    """Two writers must not stage through the same path.

    `STATE.with_suffix('.tmp')` is one shared file: two processes saving at
    once interleave into it and the rename publishes a corrupted mix. The
    rename is atomic, but only if what it renames is private.
    """
    source = (WORKER / "live_watch.py").read_text(encoding="utf-8")
    body = source.split('"""', 2)[-1]
    code = "\n".join(l for l in body.splitlines()
                     if not l.strip().startswith("#"))
    assert 'with_suffix(".tmp")' not in code, \
        "shared temp path — two writers corrupt each other"
    assert "mkstemp" in code, "state writes should stage through mkstemp"


def test_state_has_a_locked_transaction_helper():
    """Read-modify-write without a lock loses updates silently."""
    import live_watch
    assert hasattr(live_watch, "state_transaction")


def test_the_lock_paths_do_not_depend_on_TMPDIR(monkeypatch):
    """A lock under $TMPDIR is not a lock.

    macOS gives a shell a per-user TMPDIR and launchd /tmp, so the service and
    a manual run would take DIFFERENT locks — the exact silent failure the
    lock exists to prevent.
    """
    import importlib
    import live_watch
    import run_batch

    monkeypatch.delenv("TMPDIR", raising=False)
    importlib.reload(live_watch)
    without = str(live_watch.STATE)

    monkeypatch.setenv("TMPDIR", "/var/folders/xx/per-user/T/")
    importlib.reload(live_watch)
    with_tmp = str(live_watch.STATE)

    assert without == with_tmp, "state path moves with TMPDIR"

    importlib.reload(run_batch)
    lock = str(run_batch.Job(login="x", vod_id="1").lock_path)
    assert "/var/folders" not in lock, "job lock lives under TMPDIR"
