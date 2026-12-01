"""Regression tests for bugs fixed in 0.6.0."""

import http.client
import json
import threading
from io import StringIO

import pandas as pd
import pytest

from plaque.api_formatter import cell_to_json, format_result
from plaque.ast_parser import ASTParser, parse_ast
from plaque.cell import Cell, CellType
from plaque.dependency_analyzer import analyze_cell_dependencies
from plaque.display import to_renderable
from plaque.environment import Environment
from plaque.formatter import format
from plaque.processor import Processor
from plaque.renderables import Text
from plaque.scratchpad import ScratchpadManager
from plaque.server import NotebookHTTPServer, ReusableTCPServer


def code(source):
    return Cell(CellType.CODE, source, 1)


def run(processor, source):
    processor.process_cells(list(parse_ast(StringIO(source))))
    return processor.cells


@pytest.mark.parametrize(
    "source, provides, requires",
    [
        ("df = df.dropna()", {"df"}, {"df"}),
        ("x += 1", {"x"}, {"x"}),
        ("x = 1\nprint(x)", {"x"}, set()),
        ("@dec\ndef f(a=d, *args, k): return a + k + g", {"f"}, {"dec", "d", "g"}),
        ("def f():\n    loc = 1\n    return loc", {"f"}, set()),
        ("def f():\n    global n\n    n = 1", {"f", "n"}, set()),
        ("class A(Base): pass", {"A"}, {"Base"}),
        ("g = lambda q: q + z", {"g"}, {"z"}),
        ("y = [a + b for a, b in c]", {"y"}, {"c"}),
        ("%matplotlib inline\nx = y", {"x"}, {"y"}),
        ("%%time\nx = y", {"x"}, {"y"}),
        ("files = !ls", {"files"}, set()),
    ],
)
def test_dependency_analysis(source, provides, requires):
    assert analyze_cell_dependencies(code(source)) == (provides, requires)


def test_edit_reruns_cells_that_rebind_the_variable():
    processor = Processor()
    run(processor, "# %%\nx = 1\n# %%\nx = x + 1\n# %%\nx")
    assert run(processor, "# %%\nx = 5\n# %%\nx = x + 1\n# %%\nx")[2].result == 6


def test_redefined_builtins_are_tracked():
    processor = Processor()
    run(processor, "# %%\nid = 1\n# %%\nid")
    assert run(processor, "# %%\nid = 2\n# %%\nid")[1].result == 2


def test_inserting_markdown_reruns_nothing():
    processor = Processor()
    run(processor, "# %%\nx = 1\n# %%\ny = 2")
    cells = run(processor, '"""hi"""\n# %%\nx = 1\n# %%\ny = 2')
    assert [c.counter for c in cells if c.is_code] == [1, 2]
    assert processor.environment.counter == 2


def test_deleting_a_provider_reruns_its_dependents():
    processor = Processor()
    run(processor, "# %%\nx = 1\n# %%\nx = 2\n# %%\ny = x\n# %%\nz = 0")
    cells = run(processor, "# %%\nx = 1\n# %%\ny = x\n# %%\nz = 0")
    assert [c.counter for c in cells] == [1, 5, 4]


def test_markdown_turned_into_code_is_executed():
    processor = Processor()
    run(processor, "# %% [markdown]\nx = 1")
    run(processor, "# %%\nx = 1")
    assert processor.environment.locals["x"] == 1


def test_first_cell_counts_as_executed():
    cell = run(Processor(), "x = 1")[0]
    assert cell_to_json(cell, 0)["execution"]["status"] == "success"


def test_results_whose_type_resembles_matplotlib_are_shown():
    env = Environment()
    for source in ("class Figure: pass\nFigure()", "class Context: pass\n[Context()]"):
        cell = code(source)
        env.execute_cell(cell)
        assert cell.result is not None


def test_failing_cell_does_not_leak_figures():
    plt = pytest.importorskip("matplotlib.pyplot")
    Environment().execute_cell(
        code("import matplotlib.pyplot as plt\nplt.plot([1])\n1 / 0")
    )
    assert plt.get_fignums() == []


def test_syntax_error_is_escaped():
    cell = code('x = "<b>" +* 2')
    Environment().execute_cell(cell)
    assert "<b>" not in cell.error and "&lt;b&gt;" in cell.error


def test_empty_repr_falls_through():
    class Empty:
        def _repr_png_(self):
            return None

    assert isinstance(to_renderable(Empty()), Text)


def test_template_placeholders_in_notebook_are_kept():
    page = format([Cell(CellType.MARKDOWN, "a {source_data} {content} b", 1)])
    assert "a {source_data} {content} b" in page


def test_marker_metadata():
    _, _, metadata = ASTParser().parse_cell_boundary("# %% t a=1 b=\"x y\" c='z'")
    assert metadata == {"a": "1", "b": "x y", "c": "z"}


def test_indented_commented_out_code_stays_code():
    cells = list(parse_ast(StringIO("# %%\n#     x = 1\n\ny = 2")))
    assert [c.type for c in cells] == [CellType.CODE]


def test_null_byte_does_not_collapse_notebook():
    cells = list(parse_ast(StringIO('"""A"""\na = "\0"\n"""B"""')))
    assert len(cells) == 3


def test_api_results():
    class Rich:
        def _repr_html_(self):
            return "<b>hi</b>"

    class Figure:  # e.g. plotly's, which has no savefig
        pass

    frame = format_result(pd.DataFrame({"a": [float("nan"), 1.0]}))
    assert frame["data"] == [{"a": None}, {"a": 1.0}]
    assert format_result(Rich()) == {"type": "text/html", "data": "<b>hi</b>"}
    assert format_result(Figure())["type"] == "text/plain"
    assert format_result("text") == {"type": "text/plain", "data": "text"}


@pytest.fixture
def server(tmp_path):
    """A running server; yields a function making requests to it."""
    (tmp_path / "images").mkdir()
    (tmp_path / "images" / "cell_1_img.png").write_bytes(b"notebook image")
    (tmp_path / "secret.txt").write_text("secret")
    notebook = NotebookHTTPServer(tmp_path / "n.py")
    notebook.temp_dir = str(tmp_path)
    processor = Processor()
    run(
        processor,
        "# %%\nimport pandas as pd\npd.DataFrame({'t': [pd.Timestamp('2020')]})\n"
        "# %%\nx = 1\n# %%\nf'''hi {x}'''\n",
    )
    notebook.current_cells = processor.cells
    notebook.scratchpad_manager = ScratchpadManager(processor.environment)
    httpd = ReusableTCPServer(("localhost", 0), notebook._create_request_handler())
    thread = threading.Thread(target=httpd.serve_forever, daemon=True)
    thread.start()
    port = httpd.server_address[1]

    def request(method, path, body=None, headers=None):
        connection = http.client.HTTPConnection("localhost", port, timeout=20)
        connection.request(method, path, body, headers or {})
        response = connection.getresponse()
        return response.status, response.read().decode()

    request.port = port
    yield request
    httpd.shutdown()
    httpd.server_close()


@pytest.mark.parametrize(
    "path", ["/images/../secret.txt", "/images/%2e%2e/secret.txt", "/images/..%2fsecret.txt"]
)
def test_images_route_cannot_escape(server, path):
    status, body = server("GET", path)
    assert status == 404 and "secret" not in body


def test_images_route_ignores_query(server):
    assert server("GET", "/images/cell_1_img.png?v=2") == (200, "notebook image")


@pytest.mark.parametrize(
    "headers",
    [{"Origin": "https://evil.example"}, {"Origin": "null"}, {"Host": "evil.example"}],
)
def test_other_sites_cannot_run_code(server, headers):
    body = json.dumps({"code": "6 * 7"})
    assert server("POST", "/api/scratchpad/execute", body, headers)[0] == 403
    assert server("DELETE", "/api/scratchpad/session/x", None, headers)[0] == 403


def test_agents_and_own_page_can_run_code(server):
    body = json.dumps({"code": "6 * 7"})
    for headers in ({}, {"Origin": f"http://localhost:{server.port}"}):
        status, text = server("POST", "/api/scratchpad/execute", body, headers)
        assert status == 200 and json.loads(text)["result"]["data"] == "42"


def test_scratchpad_plot_does_not_overwrite_notebook_image(server):
    source = (
        "class P:\n    def _repr_png_(self): return b'scratch'\n"
        "P()"
    )
    status, text = server("POST", "/api/scratchpad/execute", json.dumps({"code": source}))
    assert json.loads(text)["result"]["type"] == "image/png"
    assert server("GET", "/images/cell_1_img.png")[1] == "notebook image"


def test_unserializable_values_are_stringified(server):
    status, text = server("GET", "/api/cell/0/output")
    assert status == 200
    assert "2020-01-01" in json.loads(text)["result"]["data"][0]["t"]


def test_template_output_is_markdown(server):
    result = json.loads(server("GET", "/api/cell/2/output")[1])["result"]
    assert result == {"type": "text/markdown", "data": "hi 1"}
