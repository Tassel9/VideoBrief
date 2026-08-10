from pathlib import Path

import pytest

from storage.object_store import LocalObjectStore


@pytest.mark.asyncio
async def test_local_object_store_put_presign_publish_and_delete(tmp_path):
    store = LocalObjectStore(tmp_path / "objects")
    assert (await store.health_check())["available"] is True
    uri = await store.put_bytes("media/m-1/original.mp4", b"video", content_type="video/mp4")

    assert uri == "local://media/m-1/original.mp4"
    target = Path(await store.presigned_get(uri))
    assert target.read_bytes() == b"video"
    assert await store.get_bytes(uri) == b"video"

    frame = tmp_path / "frame.jpg"
    frame.write_bytes(b"frame")
    frame_uri = await store.publish_frame("m-1", frame, 1200)
    assert frame_uri == "local://media/m-1/frames/000000001200.jpg"
    assert Path(await store.presigned_get(frame_uri)).read_bytes() == b"frame"

    await store.delete(uri)
    assert not target.exists()


@pytest.mark.asyncio
async def test_local_object_store_rejects_path_traversal(tmp_path):
    store = LocalObjectStore(tmp_path / "objects")
    with pytest.raises(ValueError):
        await store.put_bytes("../outside.txt", b"no")
