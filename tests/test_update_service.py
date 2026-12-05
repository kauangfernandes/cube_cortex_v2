"""Testes da atualização Git sem acesso a remotos externos."""

import shutil
import subprocess
import sys
from pathlib import Path
from unittest.mock import Mock

import pytest
from flask import Flask

from app.routes import services_routes
from app.services.update_service import UpdateError, UpdateService


class FakeCommands:
    def __init__(self, base_dir: Path) -> None:
        self.calls: list[tuple[str, ...]] = []
        self.base_dir = base_dir
        self.behind = 0
        self.ahead = 0
        self.dirty = False
        self.offline = False
        self.no_repo = False
        self.no_upstream = False
        self.requirements_changed = False
        self.pip_fails = False
        self.pulled = False

    def __call__(self, command, **kwargs):
        args = tuple(command)
        self.calls.append(args)
        if args[0] != "git":
            if self.pip_fails:
                raise subprocess.CalledProcessError(1, args)
            return subprocess.CompletedProcess(args, 0, stdout="", stderr="")
        git = args[1:]
        if self.no_repo:
            raise subprocess.CalledProcessError(128, args)
        if git == ("rev-parse", "--show-toplevel"):
            output = str(self.base_dir)
        elif git == ("fetch", "origin"):
            if self.offline:
                raise subprocess.TimeoutExpired(args, kwargs["timeout"])
            output = ""
        elif git == ("rev-parse", "--short=12", "HEAD"):
            output = "111111111111"
        elif git == ("symbolic-ref", "--quiet", "--short", "HEAD"):
            output = "main"
        elif git == ("rev-parse", "--abbrev-ref", "--symbolic-full-name", "@{u}"):
            if self.no_upstream:
                raise subprocess.CalledProcessError(128, args)
            output = "origin/main"
        elif git == ("rev-parse", "--short=12", "origin/main"):
            output = "222222222222" if self.behind else "111111111111"
        elif git == ("rev-list", "--left-right", "--count", "HEAD...origin/main"):
            output = f"{self.ahead}\t{self.behind}"
        elif git == ("log", "-5", "--format=%s", "HEAD..origin/main"):
            output = "Novidade 1\nNovidade 2"
        elif git == ("status", "--porcelain", "--untracked-files=no"):
            output = " M app.py" if self.dirty else ""
        elif git == ("rev-parse", "HEAD"):
            output = "newcommit" if self.pulled else "oldcommit"
        elif git in (("pull", "--ff-only"), ("pull", "--ff-only", "origin", "main")):
            self.pulled = True
            output = ""
        elif git == ("diff", "--name-only", "oldcommit", "newcommit", "--", "requirements.txt"):
            output = "requirements.txt" if self.requirements_changed else ""
        else:
            raise AssertionError(f"Comando inesperado: {args}")
        return subprocess.CompletedProcess(args, 0, stdout=output, stderr="")


@pytest.fixture
def commands(monkeypatch, tmp_path):
    fake = FakeCommands(tmp_path)
    monkeypatch.setattr(subprocess, "run", fake)
    return fake


@pytest.fixture
def service(tmp_path):
    return UpdateService(tmp_path)


def test_up_to_date_and_cache_force(service, commands):
    result = service.check_for_updates()
    assert result["behind_count"] == 0
    assert result["update_available"] is False
    assert result["commits"] == []
    assert result["can_auto_update"] is True
    result["commits"].append("mutação")
    assert service.check_for_updates()["commits"] == []
    assert commands.calls.count(("git", "fetch", "origin")) == 1
    service.check_for_updates(force=True)
    assert commands.calls.count(("git", "fetch", "origin")) == 2


def test_frozen_package_does_not_run_git_update(service, commands, monkeypatch):
    monkeypatch.setattr(sys, "frozen", True, raising=False)
    result = service.check_for_updates()
    assert not result["can_auto_update"]
    assert "executável" in result["reason"]
    assert not commands.calls
    with pytest.raises(UpdateError):
        service.apply_update()


def test_available_update_lists_commits(service, commands):
    commands.behind = 2
    result = service.check_for_updates()
    assert result["update_available"] is True
    assert result["behind_count"] == 2
    assert result["local_commit"] == "111111111111"
    assert result["remote_commit"] == "222222222222"
    assert result["branch"] == "main"
    assert result["commits"] == ["Novidade 1", "Novidade 2"]
    assert result["can_auto_update"] is True


def test_offline_and_missing_repo_do_not_raise(service, commands):
    commands.behind = 2
    commands.offline = True
    result = service.check_for_updates()
    assert result["update_available"] is True
    assert result["can_auto_update"] is False
    assert result["fetch_failed"] is True
    assert "conexão" in result["reason"]
    commands.no_repo = True
    result = service.check_for_updates(force=True)
    assert result["update_available"] is False
    assert result["can_auto_update"] is False


@pytest.mark.parametrize("dirty,ahead", [(True, 0), (False, 1)])
def test_apply_refuses_dirty_or_diverged_branch(service, commands, dirty, ahead):
    commands.behind = 2
    commands.dirty = dirty
    commands.ahead = ahead
    assert service.check_for_updates()["can_auto_update"] is False
    with pytest.raises(UpdateError):
        service.apply_update()
    assert not any(call[1:2] == ("pull",) for call in commands.calls)


@pytest.mark.parametrize("requirements_changed", [False, True])
def test_apply_only_installs_changed_requirements(service, commands, requirements_changed):
    commands.behind = 2
    commands.requirements_changed = requirements_changed
    result = service.apply_update()
    assert result["requirements_changed"] is requirements_changed
    assert ("git", "pull", "--ff-only") in commands.calls
    assert ((sys.executable, "-m", "pip", "install", "-r", "requirements.txt") in commands.calls) is requirements_changed
    with pytest.raises(UpdateError, match="reinício"):
        service.apply_update()


def test_failed_pip_reports_partial_update(service, commands):
    commands.behind = 1
    commands.requirements_changed = True
    commands.pip_fails = True
    with pytest.raises(UpdateError, match="código foi atualizado.*dependências falhou"):
        service.apply_update()


def test_no_upstream_main_uses_explicit_origin_main(service, commands):
    commands.behind = 1
    commands.no_upstream = True
    service.apply_update()
    assert ("git", "pull", "--ff-only", "origin", "main") in commands.calls


def test_non_fetching_check_does_not_populate_remote_cache(service, commands):
    service.check_for_updates(fetch_remote=False)
    service.check_for_updates()
    assert commands.calls.count(("git", "fetch", "origin")) == 1


def test_parent_repository_is_not_used_for_updates(tmp_path, commands):
    updater = UpdateService(tmp_path / "subdirectory")
    result = updater.check_for_updates()
    assert result["can_auto_update"] is False
    assert result["fetch_failed"] is True
    assert ("git", "fetch", "origin") not in commands.calls


def test_restart_preserves_arguments_with_spaces(tmp_path):
    target = tmp_path / "restart target.py"
    target.write_text("import sys\nprint(repr(sys.argv[1:]))\n", encoding="utf-8")
    launcher = (
        "import sys; from app.services.update_service import UpdateService; "
        "sys.argv = [sys.argv[1], 'two words']; UpdateService().restart()"
    )
    result = subprocess.run(
        [sys.executable, "-c", launcher, str(target)], cwd=Path(__file__).resolve().parent.parent,
        check=True, capture_output=True, text=True, timeout=15,
    )
    assert result.stdout.strip() == "['two words']"


def test_restart_is_scheduled_after_one_second(service, monkeypatch):
    timer = Mock()
    make_timer = Mock(return_value=timer)
    monkeypatch.setattr("app.services.update_service.threading.Timer", make_timer)
    service.schedule_restart()
    make_timer.assert_called_once_with(1.0, service.restart)
    assert timer.daemon is True
    timer.start.assert_called_once_with()


@pytest.fixture
def client(monkeypatch):
    app = Flask(__name__)
    app.register_blueprint(services_routes.services_bp)
    fake = Mock()
    fake.check_for_updates.return_value = {"update_available": True, "_has_upstream": True}
    fake.apply_update.return_value = {"instance_id": "old"}
    monkeypatch.setattr(services_routes, "_update_service", fake)
    return app.test_client(), fake


def test_update_status_endpoint_supports_force(client):
    http, service = client
    result = http.get("/api/system/updates?force=1")
    assert result.status_code == 200
    assert result.json["data"] == {"update_available": True}
    service.check_for_updates.assert_called_once_with(force=True)


def test_remote_status_disables_auto_update(client):
    http, service = client
    service.check_for_updates.return_value = {"update_available": True, "can_auto_update": True}
    result = http.get("/api/system/updates", environ_base={"REMOTE_ADDR": "192.168.1.5"})
    assert result.json["data"]["can_auto_update"] is False
    assert "computador local" in result.json["data"]["reason"]


def test_apply_endpoint_schedules_restart_only_after_success(client):
    http, service = client
    headers = {"Origin": "http://localhost", "X-Cube-Update": "1"}
    result = http.post("/api/system/updates/apply", headers=headers, json={})
    assert result.status_code == 200
    assert result.json["data"]["instance_id"] == "old"
    service.apply_update.assert_called_once_with()
    service.schedule_restart.assert_called_once_with()
    service.apply_update.side_effect = UpdateError("Não foi possível atualizar.")
    service.schedule_restart.reset_mock()
    result = http.post("/api/system/updates/apply", headers=headers, json={})
    assert result.status_code == 409
    assert "Não foi possível" in result.json["error"]["message"]
    service.schedule_restart.assert_not_called()


@pytest.mark.parametrize(
    "headers,remote,host",
    [
        ({}, "127.0.0.1", "localhost"),
        ({"Origin": "http://evil.example", "X-Cube-Update": "1"}, "127.0.0.1", "localhost"),
        ({"Origin": "http://localhost", "X-Cube-Update": "1"}, "192.168.1.5", "localhost"),
        ({"Origin": "http://evil.example", "X-Cube-Update": "1"}, "127.0.0.1", "evil.example"),
    ],
)
def test_apply_endpoint_rejects_nonlocal_or_cross_origin(client, headers, remote, host):
    http, service = client
    result = http.post(
        "/api/system/updates/apply", headers={**headers, "Host": host},
        environ_base={"REMOTE_ADDR": remote},
    )
    assert result.status_code == 403
    service.apply_update.assert_not_called()


@pytest.mark.skipif(shutil.which("git") is None, reason="Git indisponível")
def test_update_against_local_git_remote(tmp_path, monkeypatch):
    remote = tmp_path / "remote.git"
    source = tmp_path / "source"
    checkout = tmp_path / "checkout"
    monkeypatch.setenv("GIT_CONFIG_NOSYSTEM", "1")
    monkeypatch.setenv("GIT_CONFIG_GLOBAL", str(tmp_path / "no-global-config"))

    def git(cwd: Path, *args: str) -> str:
        return subprocess.run(
            ["git", *args], cwd=cwd, check=True, capture_output=True, text=True,
        ).stdout.strip()

    git(tmp_path, "init", "--bare", str(remote))
    git(tmp_path, "init", "-b", "main", str(source))
    git(source, "config", "user.email", "test@example.invalid")
    git(source, "config", "user.name", "Test")
    (source / "requirements.txt").write_text("", encoding="utf-8")
    git(source, "add", "requirements.txt")
    git(source, "commit", "-m", "initial")
    git(source, "remote", "add", "origin", str(remote))
    git(source, "push", "-u", "origin", "main")
    git(tmp_path, "--git-dir", str(remote), "symbolic-ref", "HEAD", "refs/heads/main")
    git(tmp_path, "clone", str(remote), str(checkout))
    (source / "change.txt").write_text("update", encoding="utf-8")
    git(source, "add", "change.txt")
    git(source, "commit", "-m", "novidade local")
    git(source, "push")

    updater = UpdateService(checkout)
    status = updater.check_for_updates()
    assert status["behind_count"] == 1
    assert status["commits"] == ["novidade local"]
    assert status["can_auto_update"] is True
    collision = checkout / "change.txt"
    collision.write_text("untracked", encoding="utf-8")
    with pytest.raises(UpdateError, match="pull falhou"):
        updater.apply_update()
    assert collision.read_text(encoding="utf-8") == "untracked"
    collision.unlink()
    assert updater.apply_update()["requirements_changed"] is False
    assert (checkout / "change.txt").read_text(encoding="utf-8") == "update"
    assert git(checkout, "rev-parse", "HEAD") == git(source, "rev-parse", "HEAD")
