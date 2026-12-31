"""Small add-on vocabulary shared by the review and the operator table."""
from functools import lru_cache
import json
from pathlib import Path


@lru_cache(maxsize=1)
def _labels():
    path = Path(__file__).parents[1] / "resources" / "operation_review.json"
    return json.loads(path.read_text(encoding="utf-8"))


def translate(en, language):
    return _labels().get(language, {}).get(en, en)
