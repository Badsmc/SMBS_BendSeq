import unittest

from freecad.bendseq.manual_mode_config import (
    _read_fast_search_enabled, fast_search_enabled, set_fast_search_enabled,
)


class ManualModeConfigTest(unittest.TestCase):
    def test_feature_switch_reads_and_writes_freecad_user_parameters(self):
        values = {}

        class Preferences:
            def GetBool(self, key, default=False):
                return values.get(key, default)
            def SetBool(self, key, value):
                values[key] = value

        param_get = lambda path: Preferences()
        self.assertFalse(_read_fast_search_enabled(param_get))
        self.assertTrue(set_fast_search_enabled(True, param_get))
        self.assertTrue(_read_fast_search_enabled(param_get))
        self.assertTrue(fast_search_enabled(param_get))
        self.assertFalse(set_fast_search_enabled(False, param_get))
        self.assertFalse(_read_fast_search_enabled(param_get))
        self.assertFalse(fast_search_enabled(param_get))

    def test_missing_freecad_preference_api_fails_closed(self):
        self.assertFalse(_read_fast_search_enabled(lambda _path: object()))


if __name__ == "__main__":
    unittest.main()
