"""Built by CI as a stand-in for an older launcher: updates itself to the real build.

update_driver.exe <new launcher> <version> <data folder>
"""
import sys
from pathlib import Path

import self_update

if __name__ == '__main__':
    _, download, version, root = sys.argv
    try:
        assert not self_update.game_running()
        self_update.apply(self_update.installed(), download, version, root)
        result = 'updated'
    except Exception as error:
        result = repr(error)
    (Path(root) / 'result.txt').write_text(result, encoding='utf-8')
