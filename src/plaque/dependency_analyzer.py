"""Dependency analyzer for plaque notebook cells.

This module analyzes Python code cells to determine:
1. Which variables/names each cell provides (defines)
2. Which variables/names each cell requires (uses)
3. Dependencies between cells based on variable usage
"""

import ast
import builtins
import re
from difflib import SequenceMatcher
from typing import Set, Dict, List, Tuple

from IPython.core.inputtransformer2 import TransformerManager

from .cell import Cell

_BUILTIN_NAMES = set(dir(builtins)) | {"__name__", "__main__", "__file__", "get_ipython"}

# Cell magics whose body is Python running in the notebook's namespace
_PYTHON_CELL_MAGIC = re.compile(r"\s*%%(time|timeit|capture|prun)\b[^\n]*\n?")


class VariableAnalyzer(ast.NodeVisitor):
    """AST visitor to analyze variable usage in a cell.

    Nodes are visited in evaluation order, so a name only counts as required if
    it's read before the cell itself assigns it.
    """

    def __init__(self):
        self.provides: Set[str] = set()
        self.requires: Set[str] = set()
        # Local names of the enclosing functions, lambdas and comprehensions
        self.scopes: List[Set[str]] = []

    def _bind(self, name: str):
        (self.scopes[-1] if self.scopes else self.provides).add(name)

    def _read(self, name: str):
        if name not in self.provides and not any(name in s for s in self.scopes):
            self.requires.add(name)

    def visit_Name(self, node: ast.Name):
        if isinstance(node.ctx, ast.Store):
            self._bind(node.id)
        else:
            self._read(node.id)

    def visit_Assign(self, node: ast.Assign):
        self.visit(node.value)
        for target in node.targets:
            self.visit(target)

    def visit_AnnAssign(self, node: ast.AnnAssign):
        self.visit(node.annotation)
        if node.value:
            self.visit(node.value)
            self.visit(node.target)

    def visit_AugAssign(self, node: ast.AugAssign):
        self.visit(node.value)
        if isinstance(node.target, ast.Name):
            self._read(node.target.id)
        self.visit(node.target)

    def visit_NamedExpr(self, node: ast.NamedExpr):
        self.visit(node.value)
        self.visit(node.target)

    def _visit_for(self, node: ast.For | ast.AsyncFor):
        self.visit(node.iter)
        self.visit(node.target)
        for stmt in node.body + node.orelse:
            self.visit(stmt)

    visit_For = visit_AsyncFor = _visit_for

    def _visit_arguments(self, args: ast.arguments) -> Set[str]:
        """Visit defaults and annotations; return the parameter names."""
        for default in args.defaults + args.kw_defaults:
            if default is not None:
                self.visit(default)
        params = args.posonlyargs + args.args + args.kwonlyargs
        params += [arg for arg in (args.vararg, args.kwarg) if arg]
        for arg in params:
            if arg.annotation:
                self.visit(arg.annotation)
        return {arg.arg for arg in params}

    def _visit_function(self, node: ast.FunctionDef | ast.AsyncFunctionDef):
        for decorator in node.decorator_list:
            self.visit(decorator)
        params = self._visit_arguments(node.args)
        if node.returns:
            self.visit(node.returns)
        self._bind(node.name)

        shared = {
            name
            for child in ast.walk(node)
            if isinstance(child, (ast.Global, ast.Nonlocal))
            for name in child.names
        }
        # Assigning a name anywhere in a function makes it local throughout
        finder = _LocalNames()
        for stmt in node.body:
            finder.visit(stmt)
        self.scopes.append(params | (finder.names - shared))
        for stmt in node.body:
            self.visit(stmt)
        self.scopes.pop()

        for child in ast.walk(node):
            if isinstance(child, ast.Global):
                self.provides.update(child.names)

    visit_FunctionDef = visit_AsyncFunctionDef = _visit_function

    def visit_Lambda(self, node: ast.Lambda):
        self.scopes.append(self._visit_arguments(node.args))
        self.visit(node.body)
        self.scopes.pop()

    def visit_ClassDef(self, node: ast.ClassDef):
        for child in node.decorator_list + node.bases + node.keywords:
            self.visit(child)
        self.scopes.append(set())
        for stmt in node.body:
            self.visit(stmt)
        self.scopes.pop()
        self._bind(node.name)

    def _visit_comprehension(self, node):
        self.scopes.append(set())
        for generator in node.generators:
            self.visit(generator.iter)
            self.visit(generator.target)
            for condition in generator.ifs:
                self.visit(condition)
        for name in ("key", "value", "elt"):
            if getattr(node, name, None) is not None:
                self.visit(getattr(node, name))
        self.scopes.pop()

    visit_ListComp = visit_SetComp = _visit_comprehension
    visit_DictComp = visit_GeneratorExp = _visit_comprehension

    def visit_Import(self, node: ast.Import):
        for alias in node.names:
            # import os.path -> provides 'os'
            self._bind(alias.asname or alias.name.split(".")[0])

    def visit_ImportFrom(self, node: ast.ImportFrom):
        for alias in node.names:
            if alias.name != "*":  # can't determine what a star import provides
                self._bind(alias.asname or alias.name)

    def visit_ExceptHandler(self, node: ast.ExceptHandler):
        if node.type:
            self.visit(node.type)
        if node.name:
            self._bind(node.name)
        for stmt in node.body:
            self.visit(stmt)

    def visit_MatchAs(self, node: ast.MatchAs):
        self.generic_visit(node)
        if node.name:
            self._bind(node.name)

    def visit_MatchStar(self, node: ast.MatchStar):
        if node.name:
            self._bind(node.name)

    def visit_MatchMapping(self, node: ast.MatchMapping):
        self.generic_visit(node)
        if node.rest:
            self._bind(node.rest)


class _LocalNames(VariableAnalyzer):
    """Collects the names a function body binds, ignoring nested scopes."""

    def __init__(self):
        super().__init__()
        self.names = self.provides

    def _visit_function(self, node):
        self._bind(node.name)

    visit_FunctionDef = visit_AsyncFunctionDef = _visit_function

    def visit_ClassDef(self, node: ast.ClassDef):
        self._bind(node.name)


def _to_python(source: str) -> str:
    """Translate IPython syntax (magics, shell commands, help) to Python."""
    source = _PYTHON_CELL_MAGIC.sub("", source, count=1)
    return TransformerManager().transform_cell(source)


def _analyze(cell: Cell) -> Tuple[Set[str], Set[str]]:
    """Find the names a cell provides and requires, builtins included."""
    if not cell.is_code:
        # Markdown cells don't define or use variables
        return set(), set()

    try:
        tree = ast.parse(_to_python(cell.content))
    except (SyntaxError, ValueError):
        # If we can't parse the cell, assume it doesn't provide or require anything
        return set(), set()

    analyzer = VariableAnalyzer()
    analyzer.visit(tree)
    return analyzer.provides, analyzer.requires


def analyze_cell_dependencies(cell: Cell) -> Tuple[Set[str], Set[str]]:
    """Analyze a cell to determine what variables it provides and requires.

    Returns:
        Tuple of (provides, requires) sets, leaving out builtins
    """
    provides, requires = _analyze(cell)
    return provides, requires - _BUILTIN_NAMES


def build_dependency_graph(cells: List[Cell]) -> Dict[int, Set[int]]:
    """Build a dependency graph showing which cells depend on which other cells.

    Returns:
        Dictionary mapping cell index to set of cell indices it depends on
    """
    # First, analyze all cells to determine their provides/requires
    for cell in cells:
        cell.provides, cell.requires = _analyze(cell)
        cell.update_content_hash()

    # Builtins only matter if the notebook redefines them, e.g. `id = 1`
    provided = set().union(*(cell.provides for cell in cells))
    for cell in cells:
        cell.requires -= _BUILTIN_NAMES - provided

    # Build dependency graph
    dependency_graph = {}

    for i, cell in enumerate(cells):
        dependencies = set()

        # For each variable this cell requires
        for var in cell.requires:
            # Find the most recent cell that provides this variable
            for j in range(i - 1, -1, -1):  # Search backwards
                if var in cells[j].provides:
                    dependencies.add(j)
                    break

        cell.depends_on = dependencies
        dependency_graph[i] = dependencies

    return dependency_graph


def find_cells_to_rerun(cells: List[Cell], changed_cell_indices: Set[int]) -> Set[int]:
    """Find all cells that need to be rerun based on changed cells.

    Args:
        cells: List of all cells
        changed_cell_indices: Set of indices of cells that have changed

    Returns:
        Set of cell indices that need to be rerun
    """
    to_rerun = set(changed_cell_indices)

    # Keep adding cells that depend on cells we need to rerun
    changed = True
    while changed:
        changed = False
        for i, cell in enumerate(cells):
            if i not in to_rerun and cell.depends_on & to_rerun:
                to_rerun.add(i)
                changed = True

    return to_rerun


def match_cells(old_cells: List[Cell], new_cells: List[Cell]) -> Dict[int, int]:
    """Match the runnable cells that are unchanged between two versions.

    Cells are aligned by content, so adding or removing cells (markdown ones in
    particular) doesn't make the cells around them count as changed.

    Returns:
        Dictionary mapping indices in new_cells to indices in old_cells
    """
    old = [i for i, cell in enumerate(old_cells) if cell.is_code]
    new = [i for i, cell in enumerate(new_cells) if cell.is_code]
    matcher = SequenceMatcher(
        None,
        [(old_cells[i].type, old_cells[i].content) for i in old],
        [(new_cells[i].type, new_cells[i].content) for i in new],
        autojunk=False,
    )
    return {
        new[block.b + k]: old[block.a + k]
        for block in matcher.get_matching_blocks()
        for k in range(block.size)
    }


def detect_changed_cells(old_cells: List[Cell], new_cells: List[Cell]) -> Set[int]:
    """Find the runnable cells in new_cells that can't reuse an old result.

    That's every new or edited cell, plus cells whose variables are now
    provided by different cells than before. Requires the dependency graph of
    both versions.
    """
    matches = match_cells(old_cells, new_cells)
    changed = set()
    for i, cell in enumerate(new_cells):
        if not cell.is_code:
            continue
        if i not in matches:
            changed.add(i)
            continue
        providers = {matches.get(j) for j in cell.depends_on}
        if providers != old_cells[matches[i]].depends_on:
            changed.add(i)
    return changed
