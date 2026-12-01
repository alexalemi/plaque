"""Handles the core persistence logic for notebooks."""

from .cell import Cell, empty_code_cell
from .environment import Environment
from .dependency_analyzer import (
    build_dependency_graph,
    find_cells_to_rerun,
    detect_changed_cells,
    match_cells,
)

import logging

logger = logging.getLogger(__name__)


class Processor:
    def __init__(self, use_dependency_tracking: bool = True):
        self.environment = Environment()
        self.cells: list[Cell] = []
        self.use_dependency_tracking = use_dependency_tracking

    def process_cells(self, cells: list[Cell]) -> list[Cell]:
        if self.use_dependency_tracking:
            return self._process_cells_with_dependencies(cells)
        else:
            return self._process_cells_legacy(cells)

    def _process_cells_legacy(self, cells: list[Cell]) -> list[Cell]:
        """Original processing logic for backwards compatibility."""
        previous_code_cells = (cell for cell in self.cells if cell.is_code)
        off_script = False
        output = []
        for cell in cells:
            if cell.is_code:
                previous_code_cell = next(previous_code_cells, empty_code_cell)
                if off_script or (cell.content != previous_code_cell.content):
                    # if we've fallen of the script or there is a change in the code, start executing
                    off_script = True
                    self.environment.execute_cell(cell)
                    output.append(cell)
                else:
                    # Copy over the previous result
                    cell.copy_execution(previous_code_cell)
                    output.append(cell)
            else:
                output.append(cell)

        self.cells = output
        return output

    def _process_cells_with_dependencies(self, cells: list[Cell]) -> list[Cell]:
        """New processing logic with dependency tracking."""
        # Build dependency graph for new cells
        build_dependency_graph(cells)

        # Detect which cells have changed
        changed_cell_indices = detect_changed_cells(self.cells, cells)

        # Find all cells that need to be rerun
        cells_to_rerun = find_cells_to_rerun(cells, changed_cell_indices)

        logger.info(f"Changed cells: {[i + 1 for i in sorted(changed_cell_indices)]}")
        logger.info(f"Cells to rerun: {[i + 1 for i in sorted(cells_to_rerun)]}")

        # Copy over results from unchanged cells
        for new_index, old_index in match_cells(self.cells, cells).items():
            if new_index not in cells_to_rerun:
                cells[new_index].copy_execution(self.cells[old_index])

        # Execute cells that need to be rerun, in notebook order
        for i in sorted(cells_to_rerun):
            logger.info(f"Executing cell {i + 1}")
            self.environment.execute_cell(cells[i])

        self.cells = cells
        return cells
