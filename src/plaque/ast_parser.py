"""AST-based parser for plaque notebook files.

This module provides a more robust parser using Python's AST module to properly
handle cell boundaries and extract cell content. It supports both traditional
# %% markers and top-level triple-quoted strings as cell boundaries.
"""

import ast
import re
import textwrap
from dataclasses import dataclass, field
from typing import TextIO, Generator, List, Tuple, Dict
from .cell import Cell, CellType


# "# %%" starts a cell; "#%%" does too, unless it's a commented-out magic (#%%time)
MARKER_RE = re.compile(r"# %%|#\s*%%(?=\s|\[|$)")


@dataclass
class CellBoundary:
    """A cell boundary in the source code."""

    line_no: int
    boundary_type: str  # 'marker' or 'string'
    title: str = ""
    cell_type: CellType = CellType.CODE
    metadata: Dict[str, str] = field(default_factory=dict)
    # Only set for string boundaries
    end_line: int = 0
    content: str = ""


class ASTParser:
    """AST-based parser for plaque notebook files."""

    def __init__(self):
        self.source_lines: List[str] = []
        self.cell_boundaries: List[CellBoundary] = []

    @staticmethod
    def _get_string_info(line: str) -> Tuple[str, str, int] | None:
        """Extract string prefix, delimiter, and content start position.

        Returns (prefix, delimiter, content_start) or None if not a string literal.
        Handles prefixes like r, b, u, f, rb, br, fr, etc.
        Supports all Python string quote types: ', ", ''', \"\"\"
        """
        stripped = line.strip()

        # Check for string prefixes first
        prefix_match = re.match(r"^([rbufRBUF]{0,3})", stripped)
        prefix = prefix_match.group(1).lower() if prefix_match else ""
        after_prefix = stripped[len(prefix) :]

        # Check for delimiters in order of precedence (triple quotes first)
        triple_double = chr(34) * 3
        triple_single = chr(39) * 3
        double_quote = chr(34)
        single_quote = chr(39)

        for delimiter in [triple_double, triple_single, double_quote, single_quote]:
            if after_prefix.startswith(delimiter):
                content_start = len(prefix) + len(delimiter)
                return (prefix, delimiter, content_start)

        return None

    def parse_cell_boundary(self, line: str) -> Tuple[str, CellType, Dict[str, str]]:
        """Parse a cell boundary line to extract title, type, and metadata.

        Format follows jupytext:
            # %% Optional title [markdown] key1="val1" key2=val2
        """
        content = line.strip()
        match = MARKER_RE.match(content)
        if not match:
            raise ValueError(f"Invalid cell boundary line: {line}")

        content = content[match.end() :].strip()  # Remove "# %%" and whitespace

        # Look for [cell_type] marker
        cell_type = CellType.CODE
        cell_type_match = re.search(r"\[([^\]]*)\]", content)
        if cell_type_match:
            cell_type_str = cell_type_match.group(1)
            if cell_type_str.lower() in ("markdown", "md"):
                cell_type = CellType.MARKDOWN
            # Remove the [cell_type] part from content
            content = (
                content[: cell_type_match.start()].strip()
                + " "
                + content[cell_type_match.end() :].strip()
            )
            content = content.strip()

        # Now split title from metadata
        title = ""
        metadata_str = ""

        # Look for key=value patterns - check if the content starts with metadata
        if re.match(r'^\w+=["\']?[^"\']*', content):
            # Content starts with metadata, no title
            title = ""
            metadata_str = content
        else:
            # Look for metadata after whitespace
            metadata_match = re.search(r'\s+(\w+=["\']?[^"\']*)', content)
            if metadata_match:
                title = content[: metadata_match.start()].strip()
                metadata_str = content[metadata_match.start() :].strip()
            else:
                title = content.strip()
                metadata_str = ""

        # Parse metadata
        metadata = {}
        if metadata_str:
            pattern = r"""(\w+)=(?:"([^"]*)"|'([^']*)'|(\S+))"""
            for match in re.finditer(pattern, metadata_str):
                key, *values = match.groups()
                metadata[key] = next(v for v in values if v is not None)

        return title, cell_type, metadata

    @staticmethod
    def _blame_line(lines: List[str], idx: int, msg: str) -> int:
        """Find the line responsible for a syntax error reported at lines[idx].

        An unfinished statement is reported on the one after it, which may be
        a perfectly good markdown cell.
        """
        header = re.search(r"expected an indented block after .* on line (\d+)", msg)
        if header:
            return int(header.group(1)) - 1
        if msg.startswith("expected 'except' or 'finally'"):
            for i in range(idx - 1, -1, -1):
                if re.match(r"\s*try\s*:", lines[i]):
                    return i

        prev = idx - 1
        while prev >= 0 and not lines[prev].strip():
            prev -= 1
        if prev >= 0 and re.match(r"\s*@|.*\\\s*$", lines[prev]):
            return prev
        return idx

    @staticmethod
    def _parse_tolerant(source: str) -> ast.Module | None:
        """Parse source into an AST, tolerating lines that aren't valid Python.

        IPython syntax (``%magic``, ``%%cell_magic``, ``!shell``, ``x = !cmd``,
        ``obj?``) and genuine syntax errors would otherwise make ``ast.parse``
        fail for the whole file. Since the AST is only used to locate cell
        boundaries by line number, we repeatedly neutralize the offending line
        (keeping line numbers intact) and retry. Cell contents are still taken
        from the original source, so errors surface when the cell executes.
        """
        lines = source.replace("\0", " ").split("\n")
        # Each line gets two chances: first replaced by a placeholder that keeps
        # indented blocks valid, then blanked entirely (fixes unexpected indents).
        attempts: Dict[int, int] = {}
        for _ in range(2 * len(lines) + 1):
            try:
                return ast.parse("\n".join(lines))
            except SyntaxError as e:
                if e.lineno is None or not 1 <= e.lineno <= len(lines):
                    return None
                reported = e.lineno - 1
                blamed = ASTParser._blame_line(lines, reported, e.msg)
                idx = blamed if attempts.get(blamed, 0) < 2 else reported
                tries = attempts.get(idx, 0)
                if tries == 0:
                    line = lines[idx]
                    indent = line[: len(line) - len(line.lstrip())]
                    # "if 1:" keeps the body of an unfinished try block valid
                    is_try = re.match(r"\s*try\s*:", line)
                    lines[idx] = indent + ("if 1:" if is_try else "pass")
                elif tries == 1:
                    lines[idx] = ""
                else:
                    return None
                attempts[idx] = tries + 1
        return None

    def _find_cell_boundaries(self, source: str) -> List[CellBoundary]:
        """Find all cell boundaries in the source code."""
        boundaries = []
        lines = source.split("\n")
        tree = self._parse_tolerant(source)

        # Lines that continue a multi-line string can't be cell markers
        inside_string = set()
        if tree is not None:
            for node in ast.walk(tree):
                if isinstance(node, ast.JoinedStr) or (
                    isinstance(node, ast.Constant)
                    and isinstance(node.value, (str, bytes))
                ):
                    inside_string.update(range(node.lineno + 1, node.end_lineno + 1))

        # Find # %% markers
        for i, line in enumerate(lines):
            if i + 1 not in inside_string and MARKER_RE.match(line.strip()):
                title, cell_type, metadata = self.parse_cell_boundary(line)
                if title:
                    metadata = {"title": title} | metadata
                boundaries.append(
                    CellBoundary(
                        line_no=i + 1,
                        boundary_type="marker",
                        title=title,
                        cell_type=cell_type,
                        metadata=metadata,
                    )
                )

        # Find top-level string literals. Only module-level statements count.
        for node in tree.body if tree is not None else []:
            if isinstance(node, ast.Expr):
                boundary = self._string_boundary(node, lines)
                if boundary is not None:
                    boundaries.append(boundary)

        # Sort boundaries by line number
        boundaries.sort(key=lambda x: x.line_no)
        return boundaries

    def _string_boundary(self, node: ast.Expr, lines: List[str]) -> CellBoundary | None:
        """Build a markdown boundary if the statement is a bare string literal."""
        value = node.value
        is_fstring = isinstance(value, ast.JoinedStr)
        if not is_fstring and not (
            isinstance(value, ast.Constant) and isinstance(value.value, (str, bytes))
        ):
            return None

        # AST column offsets count UTF-8 bytes
        first = lines[node.lineno - 1].encode()[: node.col_offset]
        last = lines[node.end_lineno - 1].encode()[node.end_col_offset :].decode()
        rest = last.strip().lstrip(";").strip()
        if first.strip() or (rest and not rest.startswith("#")):
            return None  # shares its line with other code

        segment = "\n".join(lines[value.lineno - 1 : value.end_lineno]).encode()
        tail = len(lines[value.end_lineno - 1].encode()) - value.end_col_offset
        segment = segment[value.col_offset : len(segment) - tail].decode()

        info = self._get_string_info(segment.split("\n")[0])
        prefix, delimiter = info[:2] if info else ("", "")

        if is_fstring:
            if "f" not in prefix:
                prefix = "f" + prefix  # concatenation, e.g. "a" f"{b}"
            # Preserve the entire literal for execution, including parentheses
            # around an implicit concatenation
            content = "\n".join(lines[node.lineno - 1 : node.end_lineno])
            if last.strip():
                content = content[: len(content) - len(last)]
        else:
            # Use the source text rather than the evaluated string, so that
            # LaTeX such as $\alpha$ works without a raw string.
            body = segment[len(prefix) + len(delimiter) : -len(delimiter) or None]
            unescaped = re.sub(r"\\.", "", body, flags=re.DOTALL)
            if delimiter and segment.endswith(delimiter) and delimiter not in unescaped:
                content = body
            else:
                # Implicit concatenation
                content = value.value
                if isinstance(content, bytes):
                    content = content.decode("utf-8", "replace")

        return CellBoundary(
            line_no=node.lineno,
            boundary_type="string",
            cell_type=CellType.MARKDOWN,
            metadata={"string_prefix": prefix} if prefix else {},
            end_line=node.end_lineno,
            content=content.strip(),
        )

    @staticmethod
    def _split_markdown_body(body: List[str]) -> Tuple[str, int]:
        """Extract the markdown from the lines following a markdown marker.

        Returns (markdown, n) where n is how many lines the markdown uses. For
        a commented body, the comment prefix is removed and the markdown ends
        at the first line of code. A body that doesn't start with a comment is
        taken verbatim as markdown.
        """
        first = next((line for line in body if line.strip()), "")
        if not first.startswith("#"):
            return "\n".join(body).strip(), len(body)

        end = 0
        while end < len(body) and (body[end].startswith("#") or not body[end].strip()):
            end += 1

        if end < len(body):
            # A comment block directly above the code, separated from the
            # markdown by a blank line, documents the code.
            start = end
            while start > 0 and body[start - 1].strip():
                start -= 1
            if any(line.strip() for line in body[:start]):
                end = start

        text = "\n".join(re.sub(r"^# ?", "", line) for line in body[:end])
        return text.strip(), end

    @staticmethod
    def _split_leading_prose(body: List[str]) -> Tuple[str, int]:
        """Extract prose comments that open a code cell as markdown.

        The comments must be followed by a blank line or the end of the cell.
        Commented-out code stays in the code cell. Returns (markdown, n) as
        _split_markdown_body does, or ("", 0) if there's no prose.
        """
        first = next((i for i, line in enumerate(body) if line.strip()), None)
        if first is None or not body[first].startswith("#"):
            return "", 0
        end = first
        while end < len(body) and body[end].startswith("#"):
            end += 1
        if end < len(body) and body[end].strip():
            return "", 0

        text = "\n".join(re.sub(r"^# ?", "", line) for line in body[first:end])
        try:
            if ast.parse(textwrap.dedent(text)).body:
                return "", 0
        except (SyntaxError, ValueError):
            # Unparseable, so prose, unless it's a commented-out magic
            if re.match(r"\s*[%!]", text):
                return "", 0
        return text.strip(), end

    def parse(self, input: TextIO) -> Generator[Cell, None, None]:
        """Parse the input and yield Cell objects."""
        source = input.read().removeprefix("\ufeff").replace("\r\n", "\n")
        self.source_lines = source.split("\n")
        self.cell_boundaries = self._find_cell_boundaries(source)

        def code_cell(start: int, end: int, lineno: int, metadata=None):
            """A code cell from source_lines[start:end], unless it's blank."""
            content = "\n".join(self.source_lines[start:end]).strip()
            if content:
                yield Cell(
                    CellType.CODE, content, lineno=lineno, metadata=metadata or {}
                )

        prev_end = 0
        for i, boundary in enumerate(self.cell_boundaries):
            # Code between the previous cell and this boundary
            yield from code_cell(prev_end, boundary.line_no - 1, prev_end + 1)

            if i + 1 < len(self.cell_boundaries):
                next_start = self.cell_boundaries[i + 1].line_no - 1
            else:
                next_start = len(self.source_lines)

            if boundary.boundary_type == "string":
                prev_end = boundary.end_line
                content = boundary.content
            elif boundary.cell_type == CellType.MARKDOWN:
                body = self.source_lines[boundary.line_no : next_start]
                content, used = self._split_markdown_body(body)
                prev_end = boundary.line_no + used
            else:
                start, lineno = boundary.line_no, boundary.line_no
                metadata = boundary.metadata
                body = self.source_lines[start:next_start]
                content, used = self._split_leading_prose(body)
                if content:
                    yield Cell(
                        CellType.MARKDOWN, content, lineno=lineno, metadata=metadata
                    )
                    start += used
                    lineno, metadata = start + 1, None
                yield from code_cell(start, next_start, lineno, metadata)
                prev_end = next_start
                continue

            if content:
                yield Cell(
                    boundary.cell_type,
                    content,
                    lineno=boundary.line_no,
                    metadata=boundary.metadata,
                )

        # Remaining code after the last boundary
        yield from code_cell(prev_end, len(self.source_lines), prev_end + 1)


def parse_ast(input: TextIO) -> Generator[Cell, None, None]:
    """Parse input using AST-based parser."""
    parser = ASTParser()
    yield from parser.parse(input)


if __name__ == "__main__":
    import sys

    with open(sys.argv[1]) as f:
        for i, cell in enumerate(parse_ast(f)):
            print(i, cell)
