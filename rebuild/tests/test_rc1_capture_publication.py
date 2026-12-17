"""Actual abrupt process exits at the capture publication boundary."""

import os

import pytest

from deploy import rc1_files
from stocker_batch import paper_price_refresh as refresh


@pytest.mark.parametrize("published", [False, True])
def test_abrupt_publication_is_retryable_and_backup_safe(tmp_path, published):
    root = tmp_path / "captures"
    root.mkdir(mode=0o700)
    path = root / ("a" * 64 + ".gz")
    content = b"one immutable observation"
    pid = os.fork()
    if pid == 0:
        link = os.link

        def crash(*args, **kwargs):
            if published:
                link(*args, **kwargs)
            os._exit(88)

        os.link = crash
        try:
            refresh.publish_bytes(path, content)
        finally:
            os._exit(1)

    assert os.waitpid(pid, 0) == (pid, 88 << 8)
    assert set(root.iterdir()) == ({path} if published else set())
    if not published:
        refresh.publish_bytes(path, content)
    with pytest.raises(FileExistsError):
        refresh.publish_bytes(path, b"different bytes")
    assert path.stat().st_nlink == 1 and path.read_bytes() == content
    inventory = rc1_files.captures(root, sealed=False)
    copy = tmp_path / "backup"
    rc1_files.copy_inputs(root, copy, inventory)
    assert rc1_files.captures(copy, sealed=True) == inventory
    assert (copy / path.name).read_bytes() == content

    # Extra links outside the capture directory must still disqualify the file.
    os.link(path, tmp_path / "alias")
    with pytest.raises(ValueError):
        rc1_files.captures(root, sealed=False)
