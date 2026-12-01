"""Relative paths resolve against the notebook, whatever the launch directory."""

import sys
import threading
import time
import urllib.error
import urllib.request
from io import StringIO
from pathlib import Path

import pytest
from click.testing import CliRunner

from plaque.ast_parser import parse_ast
from plaque.cli import main, process_notebook
from plaque.formatter import embed_local_images
from plaque.processor import Processor
from plaque.server import NotebookHTTPServer, ReusableTCPServer

NOTEBOOK = '''\
# %%
text = open("data.txt").read()
# %%
import plaque_test_helper
value = plaque_test_helper.VALUE
# %%
here = __file__
# %% [markdown]
# ![pic](pic.png)
'''


@pytest.fixture
def notebook(tmp_path, monkeypatch):
    """A notebook with sibling files, launched from a different directory."""
    folder = tmp_path / "nb"
    launch = tmp_path / "launch"
    folder.mkdir()
    launch.mkdir()
    (folder / "data.txt").write_text("hello")
    (folder / "plaque_test_helper.py").write_text("VALUE = 7\n")
    (folder / "pic.png").write_bytes(b"png-bytes")
    path = folder / "n.py"
    path.write_text(NOTEBOOK)
    monkeypatch.chdir(launch)
    monkeypatch.setattr(sys, "path", list(sys.path))
    yield path
    sys.modules.pop("plaque_test_helper", None)


def test_files_imports_and_dunder_file(notebook):
    processor = Processor()
    process_notebook(notebook, processor)
    assert [c.error for c in processor.cells if c.error] == []
    ns = processor.environment.locals
    assert ns["text"] == "hello"
    assert ns["value"] == 7
    assert ns["here"] == str(notebook)


def test_notebook_chdir_persists_across_reruns(notebook):
    (notebook.parent / "sub").mkdir()
    notebook.write_text("# %%\nimport os; os.chdir('sub')\n# %%\nx = 1\n")
    processor = Processor()
    process_notebook(notebook, processor)
    notebook.write_text("# %%\nimport os; os.chdir('sub')\n# %%\nx = 2\n")
    process_notebook(notebook, processor)
    assert Path.cwd() == notebook.parent / "sub"
    assert processor.environment.locals["x"] == 2


def test_relative_output_is_relative_to_launch_directory(notebook):
    launch = Path.cwd()
    result = CliRunner().invoke(main, ["render", "../nb/n.py", "out.html"])
    assert result.exit_code == 0, result.output
    assert "data:image/png;base64,cG5nLWJ5dGVz" in (launch / "out.html").read_text()


@pytest.mark.parametrize(
    "src", ["https://x.org/a.png", "/a.png", "data:image/png;base64,AA", "no.png", "n.py"]
)
def test_unembeddable_images_are_untouched(notebook, src):
    tag = f'<img alt="a" src="{src}" />'
    assert embed_local_images(tag, notebook.parent) == tag


def test_embed_decodes_url_escapes(tmp_path):
    (tmp_path / "a b.png").write_bytes(b"x")
    assert "data:image/png" in embed_local_images('<img src="a%20b.png">', tmp_path)


def test_rerun_under_serve_keeps_notebook_directory(notebook, monkeypatch):
    """Edited cells and HTTP requests both work once the server is running."""
    servers = []

    class Server(ReusableTCPServer):
        def __init__(self, *args):
            super().__init__(*args)
            servers.append(self)

    monkeypatch.setattr("plaque.server.ReusableTCPServer", Server)
    processor = Processor()
    server = NotebookHTTPServer(notebook, port=0)
    thread = threading.Thread(
        target=server.start,
        args=(lambda path, images: process_notebook(path, processor, images),),
        kwargs={"processor": processor},
        daemon=True,
    )
    thread.start()

    def wait_for(condition):
        deadline = time.time() + 15
        while not condition() and time.time() < deadline:
            time.sleep(0.05)
        assert condition()

    wait_for(lambda: servers)
    try:
        notebook.write_text(NOTEBOOK.replace(".read()", ".read().upper()"))
        wait_for(lambda: processor.environment.locals.get("text") == "HELLO")
        assert Path.cwd() == notebook.parent
        port = servers[0].server_address[1]
        page = urllib.request.urlopen(f"http://localhost:{port}/").read().decode()
        assert "data:image/png;base64" in page
        with pytest.raises(urllib.error.HTTPError):  # sources aren't exposed
            urllib.request.urlopen(f"http://localhost:{port}/data.txt")
    finally:
        servers[0].shutdown()
        thread.join(timeout=10)


Q = '"""'


@pytest.mark.parametrize(
    "source, expected",
    [
        ("# %% [markdown]\n# # Hi\n#\n# - a\n# %%\ny = 2", [("M", "# Hi\n\n- a"), ("C", "y = 2")]),
        ("# %% [markdown]\n# Hi\ny = 2", [("M", "Hi"), ("C", "y = 2")]),
        ("# %% [markdown]\n# Hi\n\n# note\ny = 2", [("M", "Hi"), ("C", "# note\ny = 2")]),
        ("# %% [markdown]\nplain *prose*", [("M", "plain *prose*")]),
        ("#%%\nx = 1\n#%% [markdown]\n# Hi\n#%%\ny = 2", [("C", "x = 1"), ("M", "Hi"), ("C", "y = 2")]),
        ("x = 1\n#%%time\ny = 2", [("C", "x = 1\n#%%time\ny = 2")]),
        (f"{Q}\nHi\n{Q}  # note\ny = 2", [("M", "Hi"), ("C", "y = 2")]),
        (f"{Q}\nHi\n{Q};\ny = 2", [("M", "Hi"), ("C", "y = 2")]),
        (f"{Q}\nA\n# %%\nB\n{Q}\ny = 2", [("M", "A\n# %%\nB"), ("C", "y = 2")]),
        (f"rf{Q}\n{{x}}\n{Q}\ny = 2", [("M", f"rf{Q}\n{{x}}\n{Q}"), ("C", "y = 2")]),
        (f"{Q}A{Q}\ndef f():\n{Q}\nB\n{Q}\ny = 2", [("M", "A"), ("C", "def f():"), ("M", "B"), ("C", "y = 2")]),
        ("# %%\n# ## Parsing\n# Some prose\n\ndef f(): pass", [("M", "## Parsing\nSome prose"), ("C", "def f(): pass")]),
        ("# %%\n# only some prose", [("M", "only some prose")]),
        ("# %%\n# a note about y\ny = 2", [("C", "# a note about y\ny = 2")]),
        ("# %%\n# plt.plot(x)\n\ny = 2", [("C", "# plt.plot(x)\n\ny = 2")]),
        ("# %%\n# %matplotlib inline\n\ny = 2", [("C", "# %matplotlib inline\n\ny = 2")]),
        (f"{Q}A{Q}\ntry:\n    z()\n{Q}B{Q}", [("M", "A"), ("C", "try:\n    z()"), ("M", "B")]),
        (f"{Q}A{Q}\n@dec\n{Q}B{Q}", [("M", "A"), ("C", "@dec"), ("M", "B")]),
        (f"{Q}A{Q}\na = 1 + \\\n\n{Q}B{Q}", [("M", "A"), ("C", "a = 1 + \\"), ("M", "B")]),
        (f"{Q}é{Q}; y = 2", [("C", f"{Q}é{Q}; y = 2")]),
        ('("a"\n "b")\ny = 2', [("M", "ab"), ("C", "y = 2")]),
        (f"﻿{Q}A{Q}\ny = 2", [("M", "A"), ("C", "y = 2")]),
    ],
)
def test_markdown_cells_split(source, expected):
    cells = list(parse_ast(StringIO(source)))
    assert [(c.type.name[0], c.content) for c in cells] == expected


def test_raw_fstring_is_executed():
    processor = Processor()
    processor.process_cells(list(parse_ast(StringIO(f"x = 3\nrf{Q}v={{x}} \\alpha{Q}"))))
    assert processor.cells[1].result == "v=3 \\alpha"
