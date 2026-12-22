from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace as NS
from unittest import TestCase
from unittest.mock import patch
from freecad.bendseq.integration.sheetmetal_unfold_reader import _calculator, UnfoldReadError


class MaterialTest(TestCase):
    def setUp(self):
        directory = TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.path = Path(directory.name) / "steel.csv"
        self.obj = NS(MaterialSheet="csv_steel", KFactorStandard="ansi", KFactor=0.1)
        calculator = NS(from_single_value=lambda k, s: (k, s), from_spreadsheet=lambda sheet: sheet)
        modules = patch.dict("sys.modules", {
            "SheetMetalNewUnfolder": NS(BendAllowanceCalculator=calculator),
            "SheetMetalTools": NS(get_mds_directory=lambda: directory.name),
            "SheetMetalLookup": NS(interpolate_csv=lambda t,x,y: y[x.index(t)]),
        })
        modules.start()
        self.addCleanup(modules.stop)

    def test_selected_thickness_overrides_manual(self):
        self.path.write_text('t,K\n1,0.3\n"1,5","0,42"\n')
        self.assertEqual(_calculator(self.obj, None, 1.5), (0.42, "ansi"))
        self.obj.MaterialSheet = "_manual"
        self.assertEqual(_calculator(self.obj, None, 1.5), (0.1, "ansi"))

    def test_no_fallback(self):
        for content in (None, "t,K", "t,K\n1,nan", "t,K\n1,0.4\n1,0.3"):
            if content is not None:
                self.path.write_text(content)
            with self.assertRaises(UnfoldReadError):
                _calculator(self.obj, None, 1)

    def test_sheet_from_selected_document(self):
        self.obj.MaterialSheet = "Steel"
        doc = NS(getObject=lambda name: None, getObjectsByLabel=lambda name: [42])
        self.assertEqual(_calculator(self.obj, doc, 2), 42)
