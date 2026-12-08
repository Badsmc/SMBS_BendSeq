"""Verify the FAST Auto Tool Selection button enters the per-operation workflow."""
import unittest
from unittest.mock import patch

from freecad.bendseq.ui.auto_tool_selection_task import show_auto_tool_selection

MODULE = "freecad.bendseq.ui.auto_tool_selection_task"


class PerOperationFastEntryTests(unittest.TestCase):
    def test_fast_auto_tool_entry_dispatches_to_per_operation_optimizer(self):
        workspace, qt, embed = object(), object(), object()
        seeds = (object(),)
        with patch(MODULE + ".show_operation_auto_tool_selection") as workflow:
            show_auto_tool_selection(
                workspace, qt, embed, "ToolKind",
                seed_candidates=seeds,
                fallback_reason="NO_CURRENT_SAMPLED_CLEAR_CANDIDATE",
                ignore_segments=True,
            )
        workflow.assert_called_once_with(
            workspace, qt, embed, "ToolKind",
            seed_candidates=seeds,
            fallback_reason="NO_CURRENT_SAMPLED_CLEAR_CANDIDATE",
            ignore_segments=True,
        )


if __name__ == "__main__":
    unittest.main()
