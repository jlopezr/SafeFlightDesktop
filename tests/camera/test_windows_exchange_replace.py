"""Native Windows regression for the failure seen with the real WSL publisher."""

import os
import pytest
from safeflight.supervisor.exchange import open_snapshot_descriptor


@pytest.mark.skipif(os.name != "nt", reason="Windows native share-delete handle semantics")
def test_read_handle_shares_delete_without_changing_opened_bytes(tmp_path):
    current = tmp_path / "observation.json"
    temporary = tmp_path / ".observation.json.tmp"
    current.write_bytes(b"original")
    temporary.write_bytes(b"next")
    # Control: ordinary CRT opens deny deletion while the handle lives.
    with current.open("rb"):
        with pytest.raises(PermissionError):
            os.unlink(current)
    assert temporary.read_bytes() == b"next" and current.read_bytes() == b"original"
    with os.fdopen(open_snapshot_descriptor(current), "rb") as reader:
        assert not os.get_inheritable(reader.fileno())
        # Verify FILE_SHARE_DELETE directly. WSL's POSIX atomic replacement is
        # separately exercised against the real publisher. Legacy MoveFileEx
        # replacement of an open target has additional Windows restrictions.
        os.unlink(current)
        os.replace(temporary, current)
        assert reader.read() == b"original"
        assert current.read_bytes() == b"next"
