"""Catalog actions must preserve the current plan on rejected input."""
import sys
import unittest
from types import SimpleNamespace as NS
from unittest.mock import Mock, patch

from freecad.bendseq.commands.sequence_catalog_actions import sequence_catalog_mixin
from freecad.bendseq.commands.workspace_setup import _tooling_status_text


class CatalogActions(unittest.TestCase):
    def setUp(self):
        self.qt = Mock()
        self.panel = sequence_catalog_mixin(self.qt)()
        self.panel.timer = Mock()
        self.panel.timer.isActive.return_value = False
        self.panel.session = Mock(canonical_order=("A", "B"), part_label="current")
        self.panel.status = Mock()
        self.panel._stop_timer = Mock()
        self.panel._manual_sequence_prefix = ["B"]

    def test_reject_unknown_duplicate_or_wrong_part_before_validation(self):
        validator = Mock()
        module = "freecad.bendseq.core.kinematics2d.sequence_search_2d"
        with patch.dict(sys.modules, {module: validator}):
            for sequence, label in [(("X",), "current"), (("A", "A"), "current"),
                                    (("B",), "other")]:
                with self.assertRaises(ValueError):
                    self.panel.assign_catalog_sequence(
                        NS(sequence=sequence, origin="MANUAL", model_label=label))
        validator.validate_partial_planar_prefix.assert_not_called()
        self.panel._stop_timer.assert_not_called()
        self.panel.session.reset_all_bends.assert_not_called()
        self.assertEqual(self.panel._manual_sequence_prefix, ["B"])

    def test_cancel_saved_sequence_preserves_order(self):
        self.panel._saved_full_sequences = [{"bend_ids": ["A", "B"]}]
        self.qt.QInputDialog.getItem.return_value = ("", False)
        self.panel._select_saved_sequence()
        self.panel.session.set_bend_order.assert_not_called()
        self.panel._stop_timer.assert_not_called()

    def test_geometry_summary_is_read_once(self):
        setup = Mock(punch=None, die=None, match_active_bend_length=False)
        setup.geometry_status_summary.return_value = "VERIFIED"
        _tooling_status_text(setup)
        setup.geometry_status_summary.assert_called_once_with()
