import unittest

from freecad.bendseq.paths import PACKAGE, logs, user_data


class UserDataPathsTest(unittest.TestCase):
    def test_logs_are_inside_the_per_user_data_root(self):
        self.assertEqual(logs(), user_data() / "logs")
        self.assertNotEqual(logs(), PACKAGE / "logs")

    def test_motion_traces_are_stored_beneath_the_bendseq_logs_root(self):
        source = (PACKAGE / "commands" / "pressbrake_2d.py").read_text(encoding="utf-8")
        self.assertIn("self._trace_directory = logs() / \"pressbrake_traces\"", source)
        self.assertNotIn("_pressbrake_user_data_directory", source)
