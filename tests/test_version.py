from proof_of_heat import version


def test_get_display_version_reads_version_file(tmp_path, monkeypatch):
    version_file = tmp_path / "VERSION"
    version_file.write_text("1.2.3\n", encoding="utf-8")
    monkeypatch.setattr(version, "VERSION_FILE", version_file)
    monkeypatch.setattr(version, "REPO_ROOT", tmp_path)
    monkeypatch.delenv("POH_BUILD_COMMIT", raising=False)

    assert version.get_display_version() == "1.2.3"


def test_get_display_version_returns_unknown_when_version_file_missing(tmp_path, monkeypatch):
    monkeypatch.setattr(version, "VERSION_FILE", tmp_path / "VERSION")

    assert version.get_display_version() == "unknown"


def test_get_display_version_reads_commit_from_local_checkout(tmp_path, monkeypatch):
    version_file = tmp_path / "VERSION"
    version_file.write_text("1.2.3\n", encoding="utf-8")
    (tmp_path / ".git").mkdir()
    monkeypatch.setattr(version, "VERSION_FILE", version_file)
    monkeypatch.setattr(version, "REPO_ROOT", tmp_path)
    monkeypatch.delenv("POH_BUILD_COMMIT", raising=False)

    def git_output(command, *, cwd, stderr, text):
        assert command == ["git", "rev-parse", "--short=7", "HEAD"]
        assert cwd == tmp_path
        return "abcdef0\n"

    monkeypatch.setattr(version.subprocess, "check_output", git_output)

    assert version.get_display_version() == "1.2.3-abcdef0"


def test_get_display_version_prefers_built_commit(tmp_path, monkeypatch):
    version_file = tmp_path / "VERSION"
    version_file.write_text("1.2.3\n", encoding="utf-8")
    monkeypatch.setattr(version, "VERSION_FILE", version_file)
    monkeypatch.setattr(version, "_get_git_commit", lambda: "abcdef0")
    monkeypatch.setenv("POH_BUILD_COMMIT", "1234567")

    assert version.get_display_version() == "1.2.3-1234567"
