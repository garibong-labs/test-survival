from pathlib import Path

import pytest

from test_survival.stages import population

# A generated file holding this text is one the JDK parser rejects.
UNPARSEABLE = '/* unparseable */'


def offline_inventory(self, root, output):
    """SourceInventory without a JVM: the text pattern stands in for the parser."""
    root = Path(root)
    paths = [root] if root.suffix == '.java' else sorted(root.rglob('*.java'))
    result = {}
    for path in paths:
        text = path.read_text(errors='replace')
        if UNPARSEABLE in text:
            return None
        cls, found = population.pattern_methods(text)
        result[str(path.relative_to(self.exp))] = [dict(cls=cls or path.stem, name=m['name'], kind=m['kind'],
                                                        body_hash=m['body_hash']) for m in found]
    return result


@pytest.fixture(autouse=True)
def count_without_jvm(monkeypatch):
    """Unit tests count generated tests without launching the JDK parser."""
    monkeypatch.setattr(population.Counter, 'inventory', offline_inventory)
