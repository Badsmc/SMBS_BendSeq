import unittest

from freecad.bendseq.core.kinematics2d.preview_mesh_3d import PreviewFace3D, transform_preview_faces
from freecad.bendseq.core.kinematics2d.workpiece_placement_3d import PlacementTransform3D
from freecad.bendseq.ui.coin3d_viewer import _sheet_matrix

try:
    from pivy import coin
except (ImportError, OSError):
    coin = None


@unittest.skipIf(coin is None, "requires Pivy")
class SheetMatrixTest(unittest.TestCase):
    def test_preview_axes(self):
        face = PreviewFace3D(((1, 2, 3), (-80, 5, 0), (0, 0, -2)), "panel_top", "P")
        for rotation in (((1,0,0),(0,1,0),(0,0,1)),
                         ((0,-1,0),(1,0,0),(0,0,1)),
                         ((1,0,0),(0,0,-1),(0,1,0)),
                         ((0.6,0,0.8),(0,1,0),(-0.8,0,0.6))):
            placement = PlacementTransform3D(rotation, (10, -20, 7))
            matrix = _sheet_matrix(coin, placement)
            expected = transform_preview_faces((face,), placement)[0]
            for vertex, target in zip(face.vertices, expected.vertices):
                point = matrix.multVecMatrix(coin.SbVec3f(*vertex))
                for actual, value in zip(point.getValue(), target):
                    self.assertAlmostEqual(actual, value, delta=1e-5)

    def test_invalid_translation(self):
        placement = PlacementTransform3D(((1,0,0),(0,1,0),(0,0,1)), (0, float("nan"), 0))
        with self.assertRaises(ValueError):
            _sheet_matrix(coin, placement)
