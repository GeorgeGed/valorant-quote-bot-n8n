"""The path the watcher actually runs must not be broken by a refactor.

705 tests passed while the pipeline was dead. Adding the per-streamer language
choice introduced

    NameError: name 'streamer' is not defined

in transcribe_only(), and the first thing that noticed was mixwell's VOD
failing in production 40 minutes later.

The tests missed it because every one of them exercised functions directly.
Nothing walked the actual entry point the watcher uses:

    run_batch.py -> pipeline.py --save-transcript -> transcribe_only()

So this file checks the module the way Python does — name binding — rather
than the way a unit test does. It is cheap, needs no audio, and would have
caught the NameError the moment it was written.
"""

from __future__ import annotations

import ast
import builtins
from pathlib import Path

import pytest

PIPELINE = Path(__file__).parent / "pipeline.py"


def _functions():
    tree = ast.parse(PIPELINE.read_text(encoding="utf-8"))
    for node in ast.walk(tree):
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            yield node


def _bound_names(node) -> set[str]:
    """Names a function body can legally read: params, assignments, imports."""
    names = {a.arg for a in node.args.args}
    names |= {a.arg for a in node.args.kwonlyargs}
    names |= {a.arg for a in node.args.posonlyargs}
    if node.args.vararg:
        names.add(node.args.vararg.arg)
    if node.args.kwarg:
        names.add(node.args.kwarg.arg)

    for inner in ast.walk(node):
        if isinstance(inner, ast.Assign):
            for target in inner.targets:
                for sub in ast.walk(target):
                    if isinstance(sub, ast.Name):
                        names.add(sub.id)
        elif isinstance(inner, (ast.AnnAssign, ast.AugAssign)):
            if isinstance(inner.target, ast.Name):
                names.add(inner.target.id)
        elif isinstance(inner, (ast.For, ast.AsyncFor)):
            for sub in ast.walk(inner.target):
                if isinstance(sub, ast.Name):
                    names.add(sub.id)
        elif isinstance(inner, (ast.With, ast.AsyncWith)):
            for item in inner.items:
                if item.optional_vars is not None:
                    for sub in ast.walk(item.optional_vars):
                        if isinstance(sub, ast.Name):
                            names.add(sub.id)
        elif isinstance(inner, ast.ExceptHandler) and inner.name:
            names.add(inner.name)
        elif isinstance(inner, (ast.Import, ast.ImportFrom)):
            for alias in inner.names:
                names.add((alias.asname or alias.name).split(".")[0])
        elif isinstance(inner, ast.comprehension):
            for sub in ast.walk(inner.target):
                if isinstance(sub, ast.Name):
                    names.add(sub.id)
        elif isinstance(inner, ast.Lambda):
            # A lambda's own parameters are bound names like any other. Without
            # this the checker reports every `key=lambda kv: ...` in the module
            # as a NameError that Python would never raise, which is the kind
            # of false alarm that gets a real check deleted.
            names |= {a.arg for a in inner.args.args}
            names |= {a.arg for a in inner.args.kwonlyargs}
            names |= {a.arg for a in inner.args.posonlyargs}
            if inner.args.vararg:
                names.add(inner.args.vararg.arg)
            if inner.args.kwarg:
                names.add(inner.args.kwarg.arg)
        elif isinstance(inner, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
            names.add(inner.name)
        elif isinstance(inner, (ast.Global, ast.Nonlocal)):
            names.update(inner.names)
        elif isinstance(inner, ast.NamedExpr) and isinstance(inner.target, ast.Name):
            names.add(inner.target.id)
    return names


def _module_names() -> set[str]:
    tree = ast.parse(PIPELINE.read_text(encoding="utf-8"))
    names: set[str] = set(dir(builtins))
    for node in tree.body:
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
            names.add(node.name)
        elif isinstance(node, ast.Assign):
            for target in node.targets:
                for sub in ast.walk(target):
                    if isinstance(sub, ast.Name):
                        names.add(sub.id)
        elif isinstance(node, ast.AnnAssign) and isinstance(node.target, ast.Name):
            names.add(node.target.id)
        elif isinstance(node, (ast.Import, ast.ImportFrom)):
            for alias in node.names:
                names.add((alias.asname or alias.name).split(".")[0])
        elif isinstance(node, ast.Try):
            for sub in ast.walk(node):
                if isinstance(sub, (ast.Import, ast.ImportFrom)):
                    for alias in sub.names:
                        names.add((alias.asname or alias.name).split(".")[0])
    return names


def test_no_function_reads_a_name_it_cannot_see():
    """The NameError that killed mixwell's VOD, caught statically."""
    module = _module_names()
    problems = []
    for func in _functions():
        bound = _bound_names(func) | module
        for node in ast.walk(func):
            if isinstance(node, ast.Name) and isinstance(node.ctx, ast.Load):
                if node.id not in bound:
                    problems.append(f"{func.name}() line {node.lineno}: {node.id}")
    assert not problems, "unbound names in pipeline.py:\n  " + "\n  ".join(problems)


def test_transcribe_only_takes_the_streamer():
    """It picks the Whisper model, so it has to know who is talking."""
    func = next(f for f in _functions() if f.name == "transcribe_only")
    params = {a.arg for a in func.args.args} | {a.arg for a in func.args.kwonlyargs}
    assert "streamer" in params


def test_transcribe_only_is_called_with_the_streamer():
    """A default of "" would silently give a Portuguese stream English weights."""
    tree = ast.parse(PIPELINE.read_text(encoding="utf-8"))
    calls = [n for n in ast.walk(tree)
             if isinstance(n, ast.Call) and getattr(n.func, "id", "") == "transcribe_only"]
    assert calls, "transcribe_only is never called"
    for call in calls:
        kwargs = {k.arg for k in call.keywords}
        assert "streamer" in kwargs, \
            f"transcribe_only called without streamer at line {call.lineno}"


@pytest.mark.parametrize("name", ["process_vod", "transcribe_only"])
def test_both_transcription_paths_pass_a_streamer_through(name):
    """Two entry points reach transcribe_chunks; both must choose a model."""
    func = next(f for f in _functions() if f.name == name)
    for node in ast.walk(func):
        if isinstance(node, ast.Call) and getattr(node.func, "id", "") == "transcribe_chunks":
            assert len(node.args) >= 3, \
                f"{name}() calls transcribe_chunks without a streamer"
            return
    pytest.fail(f"{name}() does not call transcribe_chunks")
