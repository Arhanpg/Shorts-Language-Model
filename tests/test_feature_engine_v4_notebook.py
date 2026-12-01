from __future__ import annotations

import ast
import json
from pathlib import Path


def test_feature_engine_colab_notebook_has_valid_python_cells():
    repository_root = Path(__file__).resolve().parents[1]
    notebook_path = repository_root / "notebooks" / "colab" / "ShortsLM_Feature_Engine_v4.ipynb"
    notebook = json.loads(notebook_path.read_text(encoding="utf-8"))

    assert notebook["nbformat"] == 4
    assert notebook["cells"]

    for index, cell in enumerate(notebook["cells"]):
        if cell.get("cell_type") != "code":
            continue
        raw_source = cell.get("source", "")
        source = "".join(raw_source) if isinstance(raw_source, list) else raw_source
        # Colab shell escapes are IPython syntax, not Python statements.
        python_source = "\\n".join(
            line for line in source.splitlines()
            if not line.lstrip().startswith(("!", "%"))
        )
        ast.parse(python_source, filename=f"{notebook_path}#cell-{index}")
