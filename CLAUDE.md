# Plaque - Interactive Python Notebook Library

Plaque is a local-first notebook system that turns regular Python files into interactive notebooks with live updates. This guide covers how to use Plaque effectively for notebook development.

## Basic Usage

### Creating Notebook Cells
Plaque supports three cell formats:

**Traditional markers:**
```python
# %%
x = 42
print(f"The answer is {x}")

# %% [markdown]
# # This is a markdown cell
# You can write **bold** text and *italic* text

# %%
import matplotlib.pyplot as plt
plt.plot([1, 2, 3, 4])
plt.show()
```

Under a plain `# %%`, prose comments followed by a blank line (or the end of
the cell) also become a markdown cell. Commented-out code stays code.

**Multiline comments (recommended):**
```python
"""
# Getting Started
This is a markdown cell using multiline strings.
You can include LaTeX: $E = mc^2$
"""

x = 42  # Regular Python code

"""
## Results
The value of x is displayed below:
"""

x  # This will be displayed as output
```

**F-style comments (programmatic templating):**
```python
f"""
# Dynamic Analysis Report

Generated: {datetime.now().strftime('%Y-%m-%d %H:%M:%S')}
Dataset: {dataset_name}
"""

dataset_name = "User Metrics"
sample_count = 1000
mean_value = 42.5

f"""
## Key Findings

- Sample size: {sample_count:,} observations
- Average value: {mean_value:.2f}
- Status: {'✅ Complete' if sample_count > 500 else '⚠️ Insufficient data'}

The analysis shows {sample_count} data points with an average of {mean_value}.
"""
```

### Running Your Notebook

**Generate static HTML:**
```bash
plaque render notebook.py output.html --open
```

**Live development with auto-reload:**
```bash
plaque serve notebook.py --port 5000 --open
```

**File watching (generates HTML on changes):**
```bash
plaque watch notebook.py output.html --open
```

### Relative Paths
However plaque is launched, relative file paths, imports of neighbouring modules
and `__file__` behave as if you ran `python notebook.py` from the notebook's own
directory. Local images in markdown cells (`![](plot.png)`) are embedded.

## Live Updates and Output

When using `plaque serve`, your notebook updates automatically:
- **Real-time updates**: Browser refreshes when you save changes
- **Live server**: Runs at `http://localhost:5000/` (or specified port)
- **Auto-reload**: JavaScript polls `/reload_check` endpoint every second

### Getting Current Output Programmatically
If you need to access the current notebook output, you can make a GET request to the server:
```python
import requests
response = requests.get('http://localhost:5000/')
html_content = response.text
```

The `/reload_check` endpoint returns JSON with update timestamps:
```python
import requests
response = requests.get('http://localhost:5000/reload_check')
data = response.json()
print(f"Last update: {data['last_update']}")
```

## Rich Display Support

Plaque uses a Marimo-style display system with method resolution order:

1. `_display_()` method - returns any Python object (recursive)
2. `_mime_()` method - returns `(mime_type, data)` tuple
3. IPython `_repr_*_()` methods - `_repr_html_()`, `_repr_png_()`, etc.
4. Built-in type handling - matplotlib figures, pandas DataFrames, PIL images
5. `repr()` fallback

### Example Rich Outputs
```python
"""
# Data Visualization Examples
"""

import pandas as pd
import matplotlib.pyplot as plt

# DataFrames render as HTML tables
df = pd.DataFrame({'A': [1, 2, 3], 'B': [4, 5, 6]})
df

# Matplotlib figures are automatically captured
plt.figure(figsize=(8, 6))
plt.plot([1, 2, 3, 4], [1, 4, 2, 3])
plt.title('Sample Plot')
plt.show()

# HTML content
from IPython.display import HTML
HTML('<h3 style="color: blue;">Custom HTML</h3>')
```

## Best Practices

1. **Use multiline comments** for markdown cells - they're more readable
2. **Save frequently** - the live server updates on every save
3. **Keep cells focused** - one concept per cell works best
4. **Use descriptive markdown** - explain your code and results
5. **Test with `plaque serve`** - see results immediately during development

## Development Notes

For library development, see `CLAUDE.dev.md` which contains:
- Project structure details
- Architecture documentation
- Development workflow
- Testing instructions
- Implementation details

## Common Commands

```bash
# Start live development server
plaque serve notebook.py --open

# Generate final HTML output
plaque render notebook.py final_output.html

# Watch for changes and regenerate
plaque watch notebook.py --open

# Run tests (for development)
uv run pytest tests/
```

## IPython Features

Plaque uses IPython as its execution engine, enabling powerful features:

### Magic Commands
```python
# Time a single line
%timeit sum(range(1000))

# Time an entire cell
%%time
result = expensive_computation()

# List variables
%who

# Get help
my_function?
```

### Top-level Async/Await
```python
import asyncio

async def fetch_data():
    await asyncio.sleep(0.1)
    return "result"

# No asyncio.run() needed!
result = await fetch_data()
```

### Shell Commands
```python
!ls -la
!pip list | grep numpy
```

## Error Handling

Plaque provides comprehensive error handling:
- Syntax errors are highlighted with line numbers
- Runtime errors show clean tracebacks with colored output
- Internal plaque frames are filtered out
- ANSI color codes are converted to HTML for proper display
- Errors don't crash the entire notebook

Your notebook will continue running even if individual cells fail, making iterative development smooth and efficient.

## Notebook Header and Download

Rendered notebooks include a header with:
- **Plaque Notebook** link to the GitHub repository
- Generation timestamp (UTC)
- **[download]** link to retrieve the original Python source file

The source code is embedded in the HTML file (base64 encoded), so notebooks are fully self-contained and portable.

## API for AI Agents

When running `plaque serve`, Plaque exposes RESTful API endpoints that enable AI agents to interact with notebooks programmatically. This allows agents to query individual cells, inspect outputs, and understand notebook state without parsing HTML.

### API Endpoints

All API endpoints return JSON. Any origin may read (GET), but requests that run
code (POST, DELETE) are refused from other websites. When bound to localhost, they
must also be addressed to localhost.

#### List All Cells
```
GET /api/cells
```
Returns a summary of all cells in the notebook:
```json
{
  "cells": [
    {
      "index": 0,
      "type": "markdown",
      "lineno": 1,
      "is_code": false,
      "is_template": false,
      "has_error": false,
      "execution_count": null
    },
    {
      "index": 1,
      "type": "code",
      "lineno": 5,
      "is_code": true,
      "is_template": false,
      "has_error": false,
      "execution_count": 1
    }
  ]
}
```

`is_code` means the cell is executed. F-string markdown cells (templates) have
`"type": "markdown"`, `"is_code": true` and `"is_template": true`; their
execution result is the rendered text as `{"type": "text/markdown", ...}`.

#### Get Cell Details
```
GET /api/cell/{index}
```
Returns complete information for a specific cell (0-based index):
```json
{
  "index": 1,
  "type": "code",
  "lineno": 5,
  "content": "x = 42\nprint(f\"The answer is {x}\")",
  "metadata": {},
  "execution": {
    "counter": 1,
    "status": "success",
    "error": null,
    "stdout": "The answer is 42\n",
    "stderr": "",
    "result": {
      "type": "text/plain",
      "data": "42"
    }
  },
  "dependencies": {
    "provides": ["x"],
    "requires": [],
    "depends_on": []
  }
}
```

#### Get Cell Input Only
```
GET /api/cell/{index}/input
```
Returns just the cell content:
```json
{
  "index": 1,
  "content": "x = 42\nprint(f\"The answer is {x}\")"
}
```

#### Get Cell Output Only
```
GET /api/cell/{index}/output
```
Returns just the execution results:
```json
{
  "index": 1,
  "counter": 1,
  "error": null,
  "stdout": "The answer is 42\n",
  "stderr": "",
  "result": {
    "type": "text/plain",
    "data": "42"
  }
}
```

#### Get Notebook State
```
GET /api/notebook/state
```
Returns overall notebook statistics:
```json
{
  "total_cells": 5,
  "code_cells": 4,
  "markdown_cells": 1,
  "template_cells": 0,
  "executed_cells": 3,
  "error_cells": 1,
  "last_update": 1640000000000,
  "cells_with_errors": [3]
}
```
`code_cells` and `markdown_cells` count by cell type (templates count as
markdown). All API timestamps, including `last_update` here and in
`/reload_check`, are integer milliseconds since the epoch.

#### Search Cells
```
GET /api/search?q=keyword
```
Search for cells containing specific text:
```json
{
  "query": "matplotlib",
  "results": [
    {
      "index": 2,
      "type": "code",
      "lineno": 10,
      "preview": "import matplotlib.pyplot as plt..."
    }
  ]
}
```

### Result Types

The API returns different result types based on cell output:

- **Text**: `{"type": "text/plain", "data": "..."}`
- **HTML**: `{"type": "text/html", "data": "<div>...</div>"}`
- **Images**: `{"type": "image/png", "url": "/images/img_001.png", "data": "base64..."}`
- **DataFrames**: `{"type": "dataframe", "shape": [3, 2], "columns": [...], "data": [...]}`
- **JSON**: `{"type": "application/json", "data": {...}}`
- **Markdown**: `{"type": "text/markdown", "data": "# Header..."}`

### Example Agent Workflow

```python
import requests

# 1. Get notebook overview
response = requests.get('http://localhost:5000/api/cells')
cells = response.json()['cells']

# 2. Find cells with errors
response = requests.get('http://localhost:5000/api/notebook/state')
error_indices = response.json()['cells_with_errors']

# 3. Inspect a specific error
if error_indices:
    response = requests.get(f'http://localhost:5000/api/cell/{error_indices[0]}')
    cell = response.json()
    print(f"Error in cell {cell['index']}: {cell['execution']['error']}")

# 4. Search for specific content
response = requests.get('http://localhost:5000/api/search?q=matplotlib')
results = response.json()['results']
```

### Benefits for AI Agents

- **Selective Access**: Query only the cells you need
- **Structured Data**: JSON responses are easy to parse
- **Error Detection**: Quickly identify problematic cells
- **Dependency Tracking**: Understand cell relationships
- **Real-time Updates**: Poll endpoints to monitor changes
- **Image Support**: Access generated plots and visualizations

## Scratchpad

The scratchpad feature allows you to execute Python code against a **forked** copy of the notebook's execution environment. This is useful for exploring and inspecting state (checking shapes, types, values) without affecting the notebook itself.

### User Interface

When running `plaque serve`, click the ⚡ button in the bottom-right corner (or press **Ctrl+`**) to open the scratchpad panel.

- **Ctrl+Enter**: Execute code
- **Reset**: Re-fork from current notebook state
- **Clear**: Clear output history

The scratchpad operates in "ephemeral mode" by default - each execution runs in a fresh fork that's immediately discarded. This means:
- You can read all notebook variables (`df`, `model`, etc.)
- New variables you define don't persist between executions
- In-place changes (`lst.append(...)`, `df.drop(..., inplace=True)`) don't reach the notebook: before running, the scratchpad deep-copies the notebook objects your code refers to

Objects larger than 256 MB (estimated for numpy/pandas/torch data), or that can't be copied (generators, open files, locks), stay shared with the notebook; the response's `warnings` list says which. Calling a function defined in the notebook that mutates its own globals also still affects the notebook.

### Scratchpad API

AI agents can use the scratchpad via REST API endpoints:

#### Ephemeral Execution (Stateless)
```
POST /api/scratchpad/execute
Content-Type: application/json

{"code": "df.shape"}
```

Response:
```json
{
  "success": true,
  "counter": 1,
  "stdout": "",
  "stderr": "",
  "result": {"type": "text/plain", "data": "(100, 5)"},
  "error": null,
  "execution_time_ms": 12.5,
  "warnings": []
}
```

#### Persistent Sessions

For multi-step exploration where you need state to persist:

```
POST /api/scratchpad/session
```
Creates a session, returns `{"session_id": "sp_abc123", ...}`

```
POST /api/scratchpad/session/{id}/execute
{"code": "subset = df[df['value'] > 0]"}
```
Execute in the session (variables persist)

```
POST /api/scratchpad/session/{id}/reset
```
Re-fork from current notebook state

```
GET /api/scratchpad/session/{id}/variables
```
List variables with type info and notebook origin

```
DELETE /api/scratchpad/session/{id}
```
Clean up the session

### Example Agent Workflow

```python
import requests

# Inspect a variable's shape
result = requests.post('http://localhost:5000/api/scratchpad/execute',
    json={"code": "df.shape"}).json()
print(result['result']['data'])  # "(100, 5)"

# Check variable type
result = requests.post('http://localhost:5000/api/scratchpad/execute',
    json={"code": "type(model).__name__"}).json()
print(result['result']['data'])  # "RandomForestClassifier"

# Multi-step exploration with a session
session = requests.post('http://localhost:5000/api/scratchpad/session').json()
sid = session['session_id']

requests.post(f'http://localhost:5000/api/scratchpad/session/{sid}/execute',
    json={"code": "filtered = df[df['value'] > 0]"})

result = requests.post(f'http://localhost:5000/api/scratchpad/session/{sid}/execute',
    json={"code": "filtered.shape"}).json()
print(result['result']['data'])  # "(75, 5)"
```

### Benefits

- **Safe exploration**: Inspect and mutate copies without modifying notebook state
- **Quick inspection**: Check shapes, types, and values
- **Experimentation**: Try transformations before adding to notebook
- **AI agent support**: Structured JSON API for programmatic access