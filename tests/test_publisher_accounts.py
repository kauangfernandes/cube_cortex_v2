import json
from pathlib import Path
from unittest.mock import patch

import pytest
from flask import Flask

from app.database import DatabaseManager, init_db
from app.publishers import PublishResult, TikTokPublisher
from app.routes import publications, publisher_accounts


@pytest.fixture
def account_app(tmp_path):
    database = tmp_path / "test.db"
    factory = lambda: DatabaseManager(database)
    with patch("app.database.DatabaseManager", factory):
        init_db()
    video = tmp_path / "clip.mp4"
    video.write_bytes(b"video")
    with factory() as connection:
        connection.execute("INSERT INTO clips (id, source_type, file_path, title) VALUES (1, 'vod', ?, 'Clipe')",
                           (str(video),))
    app = Flask(__name__)
    app.register_blueprint(publications.publications_bp)
    app.register_blueprint(publisher_accounts.publisher_accounts_bp)
    with patch.object(publications, "DatabaseManager", factory), \
         patch.object(publisher_accounts, "DatabaseManager", factory):
        yield app, factory, tmp_path


def add_account(client, platform, token, name):
    response = client.post("/api/publishers/accounts", json={
        "platform": platform, "token": token, "display_name": name,
    })
    assert response.status_code == 201, response.json
    return response.json["data"]["account_id"]


def test_account_selection_and_scheduled_dispatch_are_isolated(account_app):
    app, factory, _ = account_app
    browser_a, browser_b = app.test_client(), app.test_client()
    first = add_account(browser_a, "tiktok", {"access_token": "first", "expires_at": 9999999999}, "A")
    second = add_account(browser_b, "tiktok", {"access_token": "second", "expires_at": 9999999999}, "B")
    assert first != second
    listing = browser_a.get("/api/publishers/accounts?platform=tiktok").json["data"]["accounts"]
    assert {item["account_id"] for item in listing} == {first, second}
    assert "first" not in json.dumps(listing)
    payload = {"clip_id": 1, "platforms": ["tiktok"], "scheduled_at": "2020-01-01T10:00"}
    assert browser_b.post("/api/publications", json=payload).status_code == 400
    scheduled = browser_a.post("/api/publications", json={**payload, "account_ids": {"tiktok": first}})
    assert scheduled.status_code == 201
    item = scheduled.json["data"]["publications"][0]
    assert item["account_id"] == first
    assert browser_b.post(f"/api/publications/{item['id']}/publish-now", json={"account_id": second}).status_code == 409
    assert browser_b.delete(f"/api/publishers/accounts/tiktok/{first}").status_code == 409
    assert browser_b.delete(f"/api/publishers/accounts/tiktok/{second}").status_code == 200
    used = []

    def publish(self, *_args, **_kwargs):
        used.append(json.loads(self.token_path.read_text(encoding="utf-8"))["access_token"])
        return PublishResult(True, "tiktok", "id", None, "ok")

    with patch.object(TikTokPublisher, "publish_clip", publish):
        assert publications.dispatch_due_publications() == 1
    assert used == ["first"]
    with factory() as connection:
        row = connection.execute("SELECT account_id, status FROM publications WHERE id = ?", (item["id"],)).fetchone()
    assert tuple(row) == (first, "published")
    assert browser_a.delete(f"/api/publishers/accounts/tiktok/{first}").status_code == 200


def test_assisted_draft_does_not_select_an_account(account_app):
    app, _, _ = account_app
    client = app.test_client()
    created = client.post("/api/publications", json={"clip_id": 1, "platforms": ["instagram"]})
    item = created.json["data"]["publications"][0]
    assert item["account_id"] is None
    assert client.post(f"/api/publications/{item['id']}/publish-now").status_code == 400


def test_scheduling_rejects_an_account_for_a_different_platform(account_app):
    app, factory, _ = account_app
    client = app.test_client()
    account = add_account(client, "tiktok", {"access_token": "token"}, "TikTok")
    response = client.post("/api/publications", json={
        "clip_id": 1, "platforms": ["youtube"], "scheduled_at": "2030-01-01T10:00",
        "account_ids": {"youtube": account},
    })
    assert response.status_code == 400
    with factory() as connection:
        assert connection.execute("SELECT COUNT(*) FROM publications").fetchone()[0] == 0


def test_legacy_token_and_scheduled_account_migrate_once(tmp_path):
    factory = lambda: DatabaseManager(tmp_path / "test.db")
    with patch("app.database.DatabaseManager", factory):
        init_db()
    with factory() as connection:
        connection.execute("INSERT INTO clips (id, source_type) VALUES (1, 'vod')")
        connection.execute(
            "INSERT INTO publications (clip_id, platform, status, scheduled_at) VALUES (1, 'youtube', 'scheduled', '2030-01-01')"
        )
    directory = tmp_path / "credentials"
    directory.mkdir()
    token = directory / "youtube_token.json"
    raw = json.dumps({"token": "legacy", "refresh_token": "refresh"})
    token.write_text(raw, encoding="utf-8")
    with patch("app.database.DatabaseManager", factory):
        init_db()
        init_db()
    with factory() as connection:
        accounts = connection.execute("SELECT * FROM publisher_accounts").fetchall()
        scheduled = connection.execute("SELECT account_id FROM publications").fetchone()
    assert len(accounts) == 1
    assert scheduled["account_id"] == accounts[0]["account_id"]
    assert token.read_text(encoding="utf-8") == raw
    assert json.loads((directory / accounts[0]["token_file"]).read_text(encoding="utf-8"))["token"] == "legacy"


def test_invalid_legacy_token_can_be_corrected_and_retried(tmp_path):
    factory = lambda: DatabaseManager(tmp_path / "test.db")
    directory = tmp_path / "credentials"
    directory.mkdir()
    token = directory / "tiktok_token.json"
    token.write_text("{", encoding="utf-8")
    with patch("app.database.DatabaseManager", factory):
        init_db()
        token.write_text('{"access_token": "valid"}', encoding="utf-8")
        init_db()
    with factory() as connection:
        assert connection.execute("SELECT COUNT(*) FROM publisher_accounts WHERE platform='tiktok'").fetchone()[0] == 1
