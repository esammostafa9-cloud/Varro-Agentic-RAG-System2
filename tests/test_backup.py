"""Backups (app/backup.py): taken while the app runs, checked, and restored with the search index
rebuilt from the original files."""

import json
import zipfile

import pytest

from app import backup, db
from app.rag import keyword, vectorstore
from tests.builders import make_pdf
from tests.conftest import parse_sse

LEASE = b"The depot lease for Pudu runs five years from 1 April 2026. Operations signs it."


@pytest.fixture
def filled(client, workspace_id, upload, fake_llm):
    """A workspace with two documents, an answered question and a task."""
    lease = upload(workspace_id, "lease.txt", LEASE).json()
    plan = upload(
        workspace_id, "plan.pdf", make_pdf([["Hire 12 field technicians before the launch."]])
    ).json()
    conv = client.post(f"/api/workspaces/{workspace_id}/conversations", json={}).json()["id"]
    fake_llm.answers = ["Five years [1]."]
    parse_sse(
        client.post(f"/api/conversations/{conv}/messages", json={"query": "How long is the lease?"}).text
    )
    task = client.post(f"/api/workspaces/{workspace_id}/tasks", json={"title": "Sign the depot lease"}).json()
    return {"lease": lease, "plan": plan, "conversation": conv, "task": task}


def _restore_elsewhere(app_env, tmp_path, monkeypatch, archive, **kwargs):
    """Point the app at an empty data folder (another machine) and restore there."""
    vectorstore.reset()
    keyword.invalidate()
    monkeypatch.setattr(app_env, "data_dir", tmp_path / "restored")
    return backup.restore(archive, progress=lambda line: None, **kwargs)


class TestCreate:
    def test_a_backup_holds_the_database_and_the_originals_but_no_index_or_key(
        self, app_env, filled, tmp_path
    ):
        (app_env.data_dir / "secret.key").write_bytes(b"not for the backup")
        archive = backup.create(tmp_path / "out")
        with zipfile.ZipFile(archive) as zf:
            names = set(zf.namelist())
        stored = {
            f"uploads/{d['id']}{'.txt' if d['kind'] == 'txt' else '.pdf'}"
            for d in (filled["lease"], filled["plan"])
        }
        assert names == {backup.DATABASE, backup.MANIFEST, *stored}
        manifest = backup.verify(archive)
        assert manifest["documents"] == 2 and manifest["missing"] == []
        assert archive.name.startswith(backup.NAME_PREFIX) and not list((tmp_path / "out").glob("*.part"))

    def test_keep_removes_only_older_backups(self, app_env, filled, tmp_path):
        out = tmp_path / "out"
        out.mkdir()
        for stamp in ("20260101-000000", "20260102-000000", "20260103-000000"):
            (out / f"{backup.NAME_PREFIX}{stamp}.zip").write_bytes(b"old")
        (out / "notes.txt").write_text("not a backup")
        newest = backup.create(out, keep=2)
        left = sorted(p.name for p in out.iterdir())
        assert left == sorted([f"{backup.NAME_PREFIX}20260103-000000.zip", newest.name, "notes.txt"])

    def test_without_a_database_there_is_nothing_to_back_up(self, app_env, tmp_path, monkeypatch):
        monkeypatch.setattr(app_env, "data_dir", tmp_path / "empty")
        with pytest.raises(backup.BackupError, match="no database"):
            backup.create(tmp_path / "out")


class TestVerify:
    def test_a_changed_file_is_caught(self, app_env, filled, tmp_path):
        archive = backup.create(tmp_path / "out")
        tampered = tmp_path / "tampered.zip"
        with zipfile.ZipFile(archive) as src, zipfile.ZipFile(tampered, "w") as dst:
            for item in src.infolist():
                data = src.read(item.filename)
                if item.filename.endswith(".txt"):
                    data = data.replace(b"five", b"nine")
                dst.writestr(item, data)
        with pytest.raises(backup.BackupError, match="damaged"):
            backup.verify(tampered)

    def test_entries_the_app_never_writes_are_refused(self, app_env, filled, tmp_path):
        archive = backup.create(tmp_path / "out")
        with zipfile.ZipFile(archive) as src:
            manifest = json.loads(src.read(backup.MANIFEST))
            entries = {i.filename: src.read(i.filename) for i in src.infolist()}
        evil = tmp_path / "evil.zip"
        manifest["files"]["../outside.txt"] = {"sha256": "0", "size": 1}
        with zipfile.ZipFile(evil, "w") as dst:
            for name, data in entries.items():
                dst.writestr(name, json.dumps(manifest) if name == backup.MANIFEST else data)
            dst.writestr("../outside.txt", b"x")
        with pytest.raises(backup.BackupError, match="never writes"):
            backup.verify(evil)
        assert not (tmp_path.parent / "outside.txt").exists()

    def test_something_else_is_not_a_backup(self, tmp_path):
        other = tmp_path / "other.zip"
        with zipfile.ZipFile(other, "w") as zf:
            zf.writestr("readme.txt", "hello")
        with pytest.raises(backup.BackupError, match="not a Sentinel backup"):
            backup.verify(other)
        (tmp_path / "broken.zip").write_bytes(b"not a zip")
        with pytest.raises(backup.BackupError, match="can't be read"):
            backup.verify(tmp_path / "broken.zip")


class TestRestore:
    def test_everything_comes_back_and_is_searchable(
        self, app_env, client, workspace_id, filled, fake_llm, tmp_path, monkeypatch
    ):
        archive = backup.create(tmp_path / "out")
        fake_llm.calls.clear()
        result = _restore_elsewhere(app_env, tmp_path, monkeypatch, archive)
        assert result["rebuilt"] == 2 and result["failed"] == 0 and result["moved_aside"] is None
        assert fake_llm.calls == []  # summaries and answers come back as they were: no model call
        with db.connect() as conn:
            assert conn.execute("SELECT COUNT(*) FROM sessions").fetchone()[0] == 0  # everyone signs in again
            titles = [r[0] for r in conn.execute("SELECT title FROM tasks")]
            asked = [r[0] for r in conn.execute("SELECT content FROM messages WHERE role = 'user'")]
            restored = conn.execute("SELECT action FROM audit_log ORDER BY id DESC LIMIT 1").fetchone()[0]
        assert titles == ["Sign the depot lease"] and asked == ["How long is the lease?"]
        assert restored == "backup.restored"
        # The index was rebuilt from each document's own file. (Semantic search is checked across
        # processes, as restore really runs: opening a second Chroma store in one process can mix
        # up its similarity results with the first's, which never happens outside a test.)
        lease = [c.page_content for c in vectorstore.document_chunks(filled["lease"]["id"])]
        assert lease == [LEASE.decode()]
        assert (
            keyword.search("technicians", workspace_id, None, 2)[0][0].metadata["document_id"]
            == filled["plan"]["id"]
        )

    def test_existing_data_is_never_overwritten_without_replace(self, app_env, filled, tmp_path):
        archive = backup.create(tmp_path / "out")
        with pytest.raises(backup.BackupError, match="--replace"):
            backup.restore(archive, progress=lambda line: None)

    def test_replace_moves_the_current_data_aside_and_keeps_this_machines_key(
        self, app_env, filled, tmp_path
    ):
        archive = backup.create(tmp_path / "out")
        (app_env.data_dir / "secret.key").write_bytes(b"this machine's key")
        vectorstore.reset()
        result = backup.restore(archive, replace=True, progress=lambda line: None)
        aside = result["moved_aside"]
        assert aside and (tmp_path / "data").exists()
        from pathlib import Path

        assert (Path(aside) / "sentinel.db").exists()  # nothing deleted
        assert (app_env.data_dir / "secret.key").read_bytes() == b"this machine's key"
        assert result["rebuilt"] == 2

    def test_a_file_gone_before_the_backup_is_marked_for_adding_again(
        self, app_env, filled, tmp_path, monkeypatch
    ):
        stored = app_env.upload_dir / f"{filled['plan']['id']}.pdf"
        stored.unlink()
        archive = backup.create(tmp_path / "out")
        assert backup.verify(archive)["missing"] == [stored.name]
        result = _restore_elsewhere(app_env, tmp_path, monkeypatch, archive)
        assert result["rebuilt"] == 1 and result["missing"] == 1
        with db.connect() as conn:
            row = conn.execute(
                "SELECT status, error FROM documents WHERE id = ?", (filled["plan"]["id"],)
            ).fetchone()
        assert row["status"] == "failed" and row["error"] == backup.MISSING_FILE


class TestCommandLine:
    def test_create_verify_and_a_refused_restore(self, app_env, filled, tmp_path, capsys):
        assert backup.main(["create", "--out", str(tmp_path / "out")]) == 0
        archive = next((tmp_path / "out").glob("*.zip"))
        assert backup.main(["verify", str(archive)]) == 0
        assert "OK: 2 documents" in capsys.readouterr().out
        assert backup.main(["restore", str(archive)]) == 1  # data is there and --replace wasn't given
        assert "--replace" in capsys.readouterr().err
        assert backup.main(["create", "--keep", "0"]) == 1
