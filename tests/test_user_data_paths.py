import unittest

from freecad.bendseq.paths import PACKAGE, logs, user_data


class UserDataPathsTest(unittest.TestCase):
    def test_logs_are_inside_the_per_user_data_root(self):
        self.assertEqual(logs(), user_data() / "logs")
        self.assertNotEqual(logs(), PACKAGE / "logs")
