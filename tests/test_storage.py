import json
from pathlib import Path

from notetaker.storage import S3Mirror


class FakeS3:
    def __init__(self):
        self.objects = {}
        self.uploads = 0

    def upload_file(self, path, bucket, key):
        self.objects[key] = Path(path).read_bytes()
        self.uploads += 1

    def download_file(self, bucket, key, dest):
        Path(dest).write_bytes(self.objects[key])

    def list_objects_v2(self, Bucket, Prefix, **kw):
        return {"Contents": [{"Key": k} for k in sorted(self.objects) if k.startswith(Prefix)], "IsTruncated": False}


def test_mirror_uploads_changes_only_and_restores_lost_sessions(tmp_path):
    root = tmp_path / "sessions"
    (root / "plan").mkdir(parents=True)
    (root / "plan" / "board.json").write_text(json.dumps({"version": 2, "history": []}))
    (root / "plan" / "board.tmp").write_text("partial write")
    s3 = FakeS3()
    m = S3Mirror(root, "b", "team/notes", client=s3)
    assert m.push("plan") == 1 and "team/notes/plan/board.json" in s3.objects
    assert not any(k.endswith(".tmp") for k in s3.objects)
    assert m.push("plan") == 0  # unchanged
    (root / "plan" / "board.json").write_text(json.dumps({"version": 2, "history": [1]}))
    assert m.push("plan") == 1

    s3.objects["team/notes/../escape.txt"] = b"nope"
    fresh = tmp_path / "new-host"
    got = S3Mirror(fresh, "b", "team/notes", client=s3).restore()
    assert got == ["plan"]
    assert json.loads((fresh / "plan" / "board.json").read_text())["history"] == [1]
    assert not (tmp_path / "escape.txt").exists()


def test_scratch_folders_are_not_mirrored(tmp_path):
    from notetaker.storage import S3Mirror
    d = tmp_path / "S"
    (d / ".manim" / "texts").mkdir(parents=True)
    (d / ".manim" / "texts" / "x.svg").write_text("cache")
    (d / "board.json").write_text("{}")
    m = S3Mirror(tmp_path, "b", "p/", client=object())
    assert [p.name for p in m._files("S")] == ["board.json"]
